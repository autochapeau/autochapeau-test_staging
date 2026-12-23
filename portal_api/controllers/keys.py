from odoo import http
from odoo.http import request

from .common import authorization_required, make_response


class KeysAPI(http.Controller):
    @http.route("/v1/keys/hyperpay", type="http", auth="none", csrf=False, methods=["GET", "OPTIONS"], cors="*")
    @authorization_required
    def v1_get_hyperpay_keys(self):
        return make_response(410, {"error": "Use the HyperPay checkout endpoint."})

    @http.route("/v1/keys/tabby", type="http", auth="none", csrf=False, methods=["GET", "OPTIONS"], cors="*")
    @authorization_required
    def v1_get_tabby_keys(self):
        max_amount_tabby_record = (
            request.env["res.config.settings"].sudo().search([("max_amount_tabby", "!=", False)], limit=1)
        )
        max_amount_value = max_amount_tabby_record.max_amount_tabby if max_amount_tabby_record else None
        return make_response(
            200,
            {
                "max_amount_tabby": max_amount_value,
            },
        )

    @http.route(["/v1/keys/mylist", "/v1/keys/yougotagift"], type="http", auth="none", methods=["GET"])
    @authorization_required
    def retired_gift_keys(self):
        return make_response(410, {"error": "Use the provider redemption flow."})
