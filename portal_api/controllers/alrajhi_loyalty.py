import logging
import re
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from math import isfinite
from urllib.parse import urlsplit
from uuid import uuid4

import requests
from psycopg2 import OperationalError, errors

from odoo import fields, http
from odoo.exceptions import UserError
from odoo.http import request

from .common import authorization_required, check_params, make_json_response

_logger = logging.getLogger(__name__)
DECLINE_CODES = {204, 301, 303}


class AlrajhiLoyaltyAPI(http.Controller):
    def _configuration(self):
        config = request.env["ir.config_parameter"].sudo()
        if config.get_param("database.is_neutralized") in ("true", "True", "1"):
            raise UserError("Mokafaa is unavailable in this test database.")
        base_url = config.get_param("alrajhi_loyalty_url", "").rstrip("/")
        merchant = config.get_param("alrajhi_loyalty_merchant_token")
        parsed = urlsplit(base_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or not merchant:
            raise UserError("Mokafaa is unavailable.")
        return config, base_url, merchant

    def _oauth_token(self, config, base_url):
        token = config.get_param("alrajhi_loyalty_oauth_token")
        try:
            expiry = datetime.fromisoformat(config.get_param("alrajhi_loyalty_oauth_token_expire_date", ""))
        except ValueError:
            expiry = None
        if token and expiry and expiry > datetime.now() + timedelta(seconds=30):
            return token
        client_id = config.get_param("alrajhi.client_id")
        client_secret = config.get_param("alrajhi.client_secret")
        if not client_id or not client_secret:
            raise UserError("Mokafaa is unavailable.")
        reply = requests.post(
            f"{base_url}/api-factory/prod/loyalty-redemption/oauth2/token",
            data={
                "grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret,
                "scope": "customer-authorization otp-validation redemption-transaction-reversal redemption-transactions",
            },
            timeout=(4, 12), allow_redirects=False,
        )
        data = reply.json()
        if not 200 <= reply.status_code < 300 or not isinstance(data, dict) or not isinstance(data.get("access_token"), str):
            raise UserError("Mokafaa did not authorize the request.")
        token = data["access_token"]
        expires_at = datetime.now() + timedelta(seconds=int(data.get("expires_in", 3600)))
        config.set_param("alrajhi_loyalty_oauth_token", token)
        config.set_param("alrajhi_loyalty_oauth_token_expire_date", expires_at.strftime("%Y-%m-%d %H:%M:%S"))
        return token

    def _post(self, base_url, operation, token, merchant, data):
        response = requests.post(
            f"{base_url}/api-factory/prod/blu-loyalty/1.0.0/{operation}",
            json=data,
            headers={"Authorization": "Bearer " + token, "merchantToken": merchant},
            timeout=(4, 12), allow_redirects=False,
        )
        result = response.json()
        if not isinstance(result, dict):
            raise ValueError("Unexpected Mokafaa response.")
        return 200 <= response.status_code < 300, result

    def _error_code(self, result):
        try:
            return int(result.get("errorCode") or 0)
        except (TypeError, ValueError):
            return 0

    @http.route("/v1/alrajhi/loyalty/otp", type="json", auth="none", csrf=False, methods=["POST"])
    @authorization_required
    def v1_alrajhi_loyalty_otp(self):
        data = request.httprequest.get_json()
        phone = data.get("phone") if isinstance(data, dict) else None
        if not isinstance(phone, str) or not re.fullmatch(r"9665[0-9]{8}", phone):
            return make_json_response(422, "Enter a valid Saudi mobile number.")
        user = request.env.user
        redemptions = request.env["portal.mokafaa.redemption"].sudo()
        outstanding = self._open_debit(redemptions, user.id)
        if outstanding:
            return self._pending(outstanding)
        if user.company_id.currency_id.name != "SAR":
            return make_json_response(422, "Mokafaa requires a SAR wallet.")
        try:
            config, base_url, merchant = self._configuration()
            card = user.partner_id._ensure_wallet_card(user.company_id)
            token = self._oauth_token(config, base_url)
            ok, result = self._post(base_url, "customer-authorization", token, merchant, {
                "mobile": phone, "currency": "SAR", "lang": "en", "mappingPosID": "1001",
            })
        except UserError as error:
            return make_json_response(422, str(error))
        except (requests.RequestException, ValueError, TypeError):
            return make_json_response(422, "Mokafaa authorization is unavailable.")
        otp = result.get("otp")
        provider_token = otp.get("otp_token") if isinstance(otp, dict) else None
        if not ok or not isinstance(provider_token, str) or not provider_token:
            return make_json_response(422, {"message": {"code": self._error_code(result)}})
        digest = sha256(provider_token.encode()).hexdigest()
        if redemptions.search_count([("provider_token_digest", "=", digest)]):
            return make_json_response(422, "Request a new Mokafaa verification code.")
        redemption = redemptions.create({
            "reference": uuid4().hex, "owner_id": user.id, "company_id": user.company_id.id,
            "card_id": card.id, "currency_id": user.company_id.currency_id.id,
            "provider_token": provider_token, "provider_token_digest": digest,
            "expires_at": fields.Datetime.now() + timedelta(minutes=10),
        })
        return make_json_response(200, {"otp_token": redemption.reference})

    @http.route("/v1/alrajhi/loyalty/redeem", type="json", auth="none", csrf=False, methods=["POST"])
    @authorization_required
    def v1_alrajhi_loyalty_redeem(self):
        data = request.httprequest.get_json()
        if not isinstance(data, dict):
            return make_json_response(422, "Invalid redemption request.")
        reference, otp = data.get("OTPToken"), data.get("OTPValue")
        if not isinstance(reference, str) or not re.fullmatch(r"[a-f0-9]{32}", reference):
            return make_json_response(422, "Request a new Mokafaa verification code.")
        record = request.env["portal.mokafaa.redemption"].sudo().search([
            ("reference", "=", reference), ("owner_id", "=", request.env.uid),
        ], limit=1)
        if not record:
            return make_json_response(404, "Mokafaa redemption not found.")
        request.env.cr.execute("SELECT id FROM portal_mokafaa_redemption WHERE id = %s FOR UPDATE", [record.id])
        record.invalidate_recordset()
        if record.state == "credited":
            return make_json_response(200, {"message": "Success", **record._balance_result()})
        if record.state == "verified":
            return self._finish(record)
        if record.state in ("processing", "review"):
            return self._pending(record)
        if record.state != "ready" or record.expires_at <= fields.Datetime.now():
            return make_json_response(422, {"message": {"code": 303}})
        if not isinstance(otp, str) or not re.fullmatch(r"[0-9]{4}", otp):
            return make_json_response(422, {"message": {"code": 301}})
        raw_amount = str(data.get("amount") or "")
        if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", raw_amount):
            return make_json_response(422, "Enter a valid SAR amount.")
        amount = Decimal(raw_amount)
        if amount <= 0:
            return make_json_response(422, "Enter a positive SAR amount.")
        try:
            config, base_url, merchant = self._configuration()
            card = request.env.user.partner_id._ensure_wallet_card(record.company_id)
            if card != record.card_id:
                raise UserError("The wallet changed. Request a new Mokafaa verification code.")
            token = self._oauth_token(config, base_url)
        except UserError as error:
            return make_json_response(422, str(error))
        except (requests.RequestException, ValueError, TypeError):
            return make_json_response(422, "Mokafaa authorization is unavailable.")

        provider_token = record.provider_token
        outstanding = self._open_debit(record, request.env.uid)
        if outstanding:
            return self._pending(outstanding)
        try:
            with request.env.cr.savepoint():
                record.write({"state": "processing", "amount": float(amount)})
        except errors.UniqueViolation as error:
            if error.diag.constraint_name != "portal_mokafaa_one_open_debit":
                raise
            return make_json_response(409, "Another redemption is already in progress.")
        # Commit the claim before charging. An HTTP retry must never repeat the bank debit.
        request.env.cr.commit()
        try:
            ok, result = self._post(base_url, "otp-validation", token, merchant, {
                "OTPValue": otp, "OTPToken": provider_token, "amount": f"{amount:.2f}",
                "language": "ar" if data.get("language") == "ar" else "en",
            })
        except (requests.RequestException, ValueError):
            record.write({"state": "review", "provider_token": False})
            return self._pending(record)

        code = self._error_code(result)
        if result.get("message") != "Success" and code in DECLINE_CODES:
            record.write({"state": "ready" if code == 301 else "declined"})
            if record.state == "declined":
                record.provider_token = False
            return make_json_response(422, {"message": {"code": code}})
        try:
            points = float(result.get("pointsAmount"))
            returned_amount = Decimal(str(result["amount"])) if "amount" in result else amount
        except (TypeError, ValueError, InvalidOperation):
            points, returned_amount = 0, None
        transaction = result.get("transactionId")
        reference = str(transaction)[:120] if isinstance(transaction, (str, int)) else False
        if (
            not ok or result.get("message") != "Success" or not isfinite(points) or points >= 0
            or returned_amount is None or not returned_amount.is_finite() or returned_amount != amount
            or result.get("currency", "SAR") != "SAR"
            or (reference and request.env["portal.mokafaa.redemption"].sudo().search_count([
                ("provider_reference", "=", reference), ("id", "!=", record.id),
            ]))
        ):
            record.write({"state": "review", "provider_token": False})
            return self._pending(record)
        record.write({
            "state": "verified", "redeemed_points": -points,
            "provider_reference": reference, "provider_token": False,
        })
        # Preserve the confirmed response even if the local wallet transaction retries.
        request.env.cr.commit()
        return self._finish(record)

    def _finish(self, record):
        try:
            with request.env.cr.savepoint():
                result = record._credit_verified()
        except OperationalError:
            raise
        except Exception as error:
            _logger.warning("Mokafaa wallet posting needs review (%s, %s)", record.reference, type(error).__name__)
            return self._pending(record)
        return make_json_response(200, {"message": "Success", **result})

    def _open_debit(self, redemptions, owner_id):
        return redemptions.search([
            ("owner_id", "=", owner_id), ("state", "in", ["processing", "verified", "review"]),
        ], limit=1)

    def _pending(self, record):
        return make_json_response(202, {"message": "Mokafaa redemption is under review.", "reference": record.reference})

    @http.route("/v1/alrajhi/loyalty/reward", type="json", auth="none", csrf=False, methods=["POST"])
    @authorization_required
    def v1_alrajhi_loyalty_reward(self):
        if not request.env.user.has_group("account.group_account_manager"):
            return make_json_response(403, "This operation requires accounting access.")
        data = request.httprequest.get_json()
        missing = check_params(data, ["amount", "phone", "branch_code"])
        if missing:
            return make_json_response(422, missing)
        result = request.env["loyalty.earn.service"].earn_alrajhi(
            data["phone"], data["amount"], branch_code=data["branch_code"],
        )
        if result.get("success"):
            return make_json_response(200, {"message": "Success"})
        return make_json_response(422, {"message": "Mokafaa reward could not be recorded."})
