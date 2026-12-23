import re
from pathlib import Path
import uuid
from base64 import b64encode
from datetime import datetime, timedelta

import pytz
import requests

from odoo import fields, http
from odoo.http import request
from odoo.exceptions import UserError

from .common import authorization_required, make_json_response


class QitafLoyaltyAPI(http.Controller):
    @http.route("/v1/qitaf/loyalty/otp", type="json", auth="none", csrf=False, methods=["POST", "OPTIONS"], cors="*")
    @authorization_required
    def v1_qitaf_loyalty_otp(self):
        data = request.httprequest.get_json(silent=True)
        phone = data.get("phone") if isinstance(data, dict) else None
        if not isinstance(phone, str) or not re.fullmatch(r"9665[0-9]{8}", phone):
            return make_json_response(422, "Enter a valid Saudi mobile number.")
        user = request.env.user
        model = request.env["portal.wallet.redemption"].sudo()
        record = model.browse()
        try:
            request.env.cr.execute("UPDATE res_partner SET write_date = write_date WHERE id = %s", [user.partner_id.id])
            open_records = model.search([
                ("owner_id", "=", user.id), ("provider", "=", "qitaf"),
                ("state", "in", ["ready", "processing", "verified", "review"]),
            ])
            if open_records.filtered(lambda row: row.state != "ready"):
                return make_json_response(409, "The previous redemption is awaiting verification.")
            open_records.unlink()
            record, _ = model._claim(user, "qitaf", uuid.uuid4().hex)
            response = self.generate_redemption_otp(phone=self.parse_phone(phone))
        except (UserError, requests.RequestException, ValueError):
            if record:
                record.unlink()
            return make_json_response(422, "Qitaf authorization is unavailable.")
        if not response.get("success"):
            record.unlink()
            return make_json_response(422, {"message": {"code": self._error_code(response)}})
        record.write({
            "phone": phone, "state": "ready",
            "expires_at": fields.Datetime.now() + timedelta(minutes=10),
        })
        return make_json_response(200, {"message": "Success", "otp_token": record.reference})

    @http.route("/v1/qitaf/loyalty/redeem", type="json", auth="none", csrf=False, methods=["POST"])
    @authorization_required
    def v1_qitaf_loyalty_redeem(self):
        data = request.httprequest.get_json(silent=True)
        if not isinstance(data, dict):
            return make_json_response(422, "Invalid redemption request.")
        reference, otp = data.get("otp_token"), data.get("otp")
        if not isinstance(reference, str) or not re.fullmatch(r"[a-f0-9]{32}", reference):
            return make_json_response(422, "Request a new verification code.")
        if not isinstance(otp, str) or not re.fullmatch(r"[0-9]{4}", otp):
            return make_json_response(422, "Enter a four-digit verification code.")
        model = request.env["portal.wallet.redemption"].sudo()
        record = model.search([
            ("provider", "=", "qitaf"), ("reference", "=", reference), ("owner_id", "=", request.env.uid),
        ], limit=1)
        if not record:
            return make_json_response(404, "Redemption not found.")
        request.env.cr.execute("SELECT id FROM portal_wallet_redemption WHERE id = %s FOR UPDATE", [record.id])
        record.invalidate_recordset()
        if record.state in ("verified", "credited"):
            return self._settle(record)
        if record.state in ("review", "processing"):
            return make_json_response(409, "Redemption is awaiting verification. Do not retry the provider.")
        if record.state != "ready" or record.expires_at <= fields.Datetime.now():
            return make_json_response(422, "Request a new verification code.")
        try:
            amount = model._positive_amount(data.get("amount"))
            user = request.env.user
            if user.partner_id._ensure_wallet_card(user.company_id) != record.card_id:
                raise UserError("The wallet changed. Request a new verification code.")
        except UserError as error:
            return make_json_response(422, str(error))
        record.write({"state": "processing", "amount": float(amount)})
        request.env.cr.commit()
        try:
            response = self.redeem_qitaf_points(self.parse_phone(record.phone), otp, float(amount), record.reference)
            if response.get("success"):
                result = response.get("data")
                if (
                    not isinstance(result, dict)
                    or model._positive_amount(result.get("Amount", result.get("amount"))) != amount
                    or not result.get("TransactionId", result.get("transaction_id"))
                ):
                    raise UserError("Qitaf result does not match the redemption.")
                record._store_verified(amount, str(result.get("TransactionId", result.get("transaction_id"))))
                request.env.cr.commit()
                return self._settle(record)
            failure = self._error_code(response)
            if failure in (1007, 1012, 1014, 1015, 1030, 2007):
                record.state = "ready"
                if failure == 2007:
                    record.expires_at = fields.Datetime.now()
                return make_json_response(422, {"message": {"code": failure}})
        except (UserError, requests.RequestException, ValueError, TypeError, AttributeError):
            pass
        record.state = "review"
        return make_json_response(409, "Redemption is awaiting verification. Do not retry the provider.")

    def _settle(self, record):
        try:
            with request.env.cr.savepoint():
                record._credit(record.amount, "qitaf_loyalty_exchange")
        except UserError:
            return make_json_response(409, "Redemption was verified and is awaiting wallet credit.")
        return make_json_response(200, {"message": "Success", **record._result()})

    @staticmethod
    def _error_code(response):
        errors = response.get("error")
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            code = errors[0].get("code")
            if str(code).isdigit():
                return int(code)
        return None

    @http.route("/v1/qitaf/loyalty/reward", type="json", auth="none", methods=["POST"])
    @authorization_required
    def v1_qitaf_loyalty_reward(self):
        return make_json_response(410, "Rewards are granted through the invoice workflow.")

    ##########################
    # Qitaf Helper functions #
    ##########################

    def parse_phone(self, number):
        if number.startswith("966") and len(number) == 12:
            return "0" + number[3:]
        return number

    def get_current_request_date(self):
        ksa_timezone = pytz.timezone("Asia/Riyadh")  # KSA timezone
        return datetime.now(ksa_timezone).strftime("%Y-%m-%dT%H:%M:%S")  # ISO 8601 format without microseconds

    def parse_response(self, response):
        try:
            data = response.json()
        except ValueError:
            data = {"error": "Invalid JSON response", "status_code": response.status_code}

        if 200 <= response.status_code < 300 and isinstance(data, dict) and not data.get("errors") and not data.get("error"):
            return {"success": True, "data": data}
        else:
            return {
                "success": False,
                "status_code": response.status_code,
                "error": data.get("errors", data) if isinstance(data, dict) else str(data),
            }

    def http_post(self, endpoint, headers=None, data=None, json=None):
        BASE_URL = request.env["ir.config_parameter"].sudo().get_param("qitaf_loyalty_url")
        config = request.env["ir.config_parameter"].sudo()
        if config.get_param("database.is_neutralized") in ("true", "True", "1") or not BASE_URL or not BASE_URL.startswith("https://"):
            raise UserError("Live Qitaf is unavailable on this database.")
        client_cert = config.get_param("qitaf.client_cert_file", "/run/secrets/qitaf-client-cert.pem")
        client_key = config.get_param("qitaf.client_key_file", "/run/secrets/qitaf-client-key.pem")
        ca_cert = config.get_param("qitaf.ca_file") or True
        if not Path(client_cert).is_file() or not Path(client_key).is_file():
            raise UserError("Qitaf client credentials are not configured.")
        response = requests.post(
            f"{BASE_URL}{endpoint}",
            cert=(client_cert, client_key),
            verify=ca_cert,
            headers=headers,
            data=data,
            json=json,
            timeout=(4, 12),
            allow_redirects=False,
        )
        return self.parse_response(response)

    def get_default_headers(self):
        qitaf_loyalty_token = request.env["ir.config_parameter"].sudo().get_param("qitaf_loyalty_token")
        qitaf_username = request.env["ir.config_parameter"].sudo().get_param("qitaf_username")
        qitaf_password = request.env["ir.config_parameter"].sudo().get_param("qitaf_password")
        auth_token = b64encode(f"{qitaf_username}:{qitaf_password}".encode()).decode("ascii")

        default_headers = {
            "Accept-Language": "en-US",
            "GlobalId": str(uuid.uuid4()),
            "X-Secret-Token": qitaf_loyalty_token,
            "Authorization": f"Basic {auth_token}",
        }
        return default_headers

    # API Function: Generate redemption OTP
    def generate_redemption_otp(self, api_version=1, phone=None):
        endpoint = f"/api/v{api_version}/redemption/otp"
        qitaf_branch_id = request.env["ir.config_parameter"].sudo().get_param("qitaf_branch_id")
        qitaf_terminal_id = request.env["ir.config_parameter"].sudo().get_param("qitaf_terminal_id")
        payload = {
            "Msisdn": phone,
            "BranchId": qitaf_branch_id,
            "TerminalId": qitaf_terminal_id,
            "RequestDate": self.get_current_request_date(),
        }
        return self.http_post(endpoint, headers=self.get_default_headers(), json=payload)

    # API Function: Redeem Qitaf points
    def redeem_qitaf_points(self, phone, otp, amount, reference, api_version=1):
        endpoint = f"/api/v{api_version}/redemption/redeem"
        qitaf_branch_id = request.env["ir.config_parameter"].sudo().get_param("qitaf_branch_id")
        qitaf_terminal_id = request.env["ir.config_parameter"].sudo().get_param("qitaf_terminal_id")
        payload = {
            "PIN": otp,
            "Amount": amount,
            "RequestDate": self.get_current_request_date(),
            "Msisdn": phone,
            "BranchId": qitaf_branch_id,
            "TerminalId": qitaf_terminal_id,
        }
        headers = self.get_default_headers()
        headers["GlobalId"] = str(uuid.UUID(reference))
        return self.http_post(endpoint, headers=headers, json=payload)
