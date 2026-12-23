import re
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from urllib.parse import urlsplit
from uuid import UUID

import requests
from odoo import http
from odoo.exceptions import UserError
from odoo.http import request

from .common import authorization_required, make_json_response


class GiftWalletAPI(http.Controller):
    @http.route(
        ["/v1/mylist/loyalty/history", "/v1/yougotagift/loyalty/history"],
        type="json", auth="none", csrf=False, methods=["POST"],
    )
    @authorization_required
    def retired_credit(self):
        return make_json_response(410, "Use the provider redemption flow.")

    @http.route(
        ["/v1/mylist/loyalty/redeem", "/v1/yougotagift/loyalty/redeem"],
        type="json", auth="none", csrf=False, methods=["POST"],
    )
    @authorization_required
    def redeem(self):
        provider = request.httprequest.path.split("/")[2]
        data = request.httprequest.get_json(silent=True)
        code = data.get("code") if isinstance(data, dict) else None
        if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,128}", code.strip()):
            return make_json_response(422, "Enter a valid gift card code.")
        code = code.strip()
        model = request.env["portal.wallet.redemption"].sudo()
        user = request.env.user
        reference = sha256(code.upper().encode()).hexdigest()
        try:
            config = self._configuration(provider)
            record, created = model._claim(user, provider, reference)
        except UserError as error:
            return make_json_response(422, str(error))
        if not created:
            return self._result(record)

        # The provider debit cannot be rolled back with the database transaction.
        request.env.cr.commit()
        try:
            amount = self._redeem_provider(provider, config, code, model)
            record._store_verified(amount)
            request.env.cr.commit()
        except (requests.RequestException, UserError, ValueError, InvalidOperation, AttributeError, TypeError):
            record.state = "review"
        return self._result(record)

    def _result(self, record):
        if record.state == "verified":
            try:
                with request.env.cr.savepoint():
                    record._credit(record.amount, f"{record.provider}_loyalty_exchange")
            except UserError:
                return make_json_response(409, "Redemption was verified and is awaiting wallet credit.")
        if record.state == "credited":
            return make_json_response(200, {"message": "Success", **record._result()})
        return make_json_response(409, "Redemption is awaiting verification. Do not retry the provider.")

    def _configuration(self, provider):
        params = request.env["ir.config_parameter"].sudo()
        if params.get_param("database.is_neutralized") in ("true", "True", "1"):
            raise UserError("Live gift-card redemption is disabled on this database.")
        base = params.get_param(f"{provider}.baseURL", "").rstrip("/")
        origin = urlsplit(base)
        if origin.scheme != "https" or not origin.hostname or origin.username or origin.password or origin.query or origin.fragment:
            raise UserError("Gift card provider configuration is unavailable.")
        if provider == "mylist":
            token = params.get_param("mylist.Token")
            if not token:
                raise UserError("Gift card provider configuration is unavailable.")
            headers = {"Authorization": f"Bearer {token}"}
            ip = params.get_param("mylist.IP")
            if ip:
                headers["x-forwarded-for"] = ip
            return base, {"headers": headers}
        username = params.get_param("yougotagift_username")
        password = params.get_param("yougotagift_password")
        if not username or not password:
            raise UserError("Gift card provider configuration is unavailable.")
        return base, {"auth": (username, password)}

    def _provider_json(self, method, url, options, **kwargs):
        result = requests.request(method, url, allow_redirects=False, timeout=(4, 12), **options, **kwargs)
        if not 200 <= result.status_code < 300:
            raise UserError("Gift card result requires verification.")
        data = result.json()
        if not isinstance(data, dict):
            raise UserError("Gift card result requires verification.")
        return data

    def _redeem_provider(self, provider, config, code, model):
        base, options = config
        if provider == "mylist":
            balance = self._provider_json(
                "GET", f"{base}/api/v1/currency/giftcards/balance_check", options,
                params={"card_number": code},
            )
            if balance.get("code") != 200:
                raise UserError("Gift card balance could not be verified.")
            amount = model._positive_amount(balance.get("data", {}).get("remaining_value"))
            result = self._provider_json(
                "POST", f"{base}/api/v1/currency/giftcards/spend", options,
                json={"giftcard": {
                    "card_number": code, "email": "admin@autochapeau.com",
                    "store_id": "AC1_SAR", "redemption_amount": float(amount),
                }},
            )
            if result.get("code") != 200:
                raise UserError("Gift card result requires verification.")
            transaction = result.get("data", {}).get("transaction", {})
            if abs(Decimal(str(transaction.get("transaction_amount")))) != amount:
                raise UserError("Gift card result does not match the quoted balance.")
            return amount

        result = self._provider_json(
            "POST", f"{base}/api/v1-1/redeem/", options,
            files={key: (None, value) for key, value in {
                "code": code, "reference_id": str(UUID(sha256(code.upper().encode()).hexdigest()[:32])),
                "store_staff_position": "Online", "store_staff_name": "Auto Chapeau",
                "store_location": "Auto Chapeau",
            }.items()},
        )
        if result.get("errors") or result.get("code") != code:
            raise UserError("Gift card result requires verification.")
        return model._positive_amount(result.get("amount"))
