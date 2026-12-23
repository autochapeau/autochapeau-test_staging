import re

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request

from .common import authorization_required, make_json_response


class LoyaltyAPI(http.Controller):
    @http.route("/v1/loyalty/exchange", type="json", auth="none", methods=["POST"])
    @authorization_required
    def v1_loyalty_exchange(self):
        data = request.httprequest.get_json(silent=True)
        reference = data.get("reference") if isinstance(data, dict) else None
        if not isinstance(reference, str) or not re.fullmatch(r"[a-f0-9-]{36}", reference):
            return make_json_response(422, "A redemption reference is required.")
        user = request.env.user
        model = request.env["portal.wallet.redemption"].sudo()
        try:
            with request.env.cr.savepoint():
                amount = model._positive_amount(data.get("points"))
                record, created = model._claim(user, "loyalty", reference)
                if created:
                    user.partner_id.sudo().with_company(user.company_id).exchange_loyalty_points_to_wallet(float(amount))
                    record.write({"state": "credited", "amount": float(amount)})
                elif record.state != "credited" or record.amount != float(amount):
                    raise UserError("Redemption reference does not match this request.")
        except UserError as error:
            return make_json_response(422, str(error))
        return make_json_response(200, {"message": "Success", **record._result()})
