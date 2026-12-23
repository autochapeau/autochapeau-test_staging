import json
import logging

from psycopg2 import OperationalError

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request

from .common import authorization_required, make_json_response
from .payment import PortalPayment

_logger = logging.getLogger(__name__)


class HyperPayController(http.Controller):
    @http.route(
        "/v1/hyperpay/checkout", type="json", auth="none", csrf=False, methods=["POST"],
    )
    @authorization_required
    def prepare(self):
        try:
            data = json.loads(request.httprequest.data)
            if not isinstance(data, dict):
                raise UserError("Invalid checkout request.")
            with request.env.cr.savepoint():
                result = request.env["portal.hyperpay.checkout"].sudo()._prepare(request.env.user, data)
        except UserError as error:
            return make_json_response(422, str(error))
        return make_json_response(200, result)

    @http.route(
        "/v1/hyperpay/mock", type="json", auth="none", csrf=False, methods=["POST"],
    )
    @authorization_required
    def simulate(self):
        data = json.loads(request.httprequest.data)
        try:
            checkouts = request.env["portal.hyperpay.checkout"].sudo()
            checkout = checkouts._owned_checkout(data.get("id"), request.env.user)
            mode, _ = checkouts._configuration()
            outcome = data.get("outcome")
            if checkout.mode != "mock" or mode != "mock" or checkout.state != "pending":
                raise UserError("This checkout cannot be simulated.")
            if outcome not in ("paid", "failed", "cancelled", "pending"):
                raise UserError("Invalid simulated payment result.")
            if checkout.mock_result == "pending":
                checkout.mock_result = outcome
        except UserError as error:
            return make_json_response(422, str(error))
        return make_json_response(200, {"message": "Simulated payment submitted."})

    @http.route(
        "/v1/hyperpay/confirm", type="json", auth="none", csrf=False, methods=["POST"],
    )
    @authorization_required
    def confirm(self):
        data = json.loads(request.httprequest.data)
        try:
            checkout = request.env["portal.hyperpay.checkout"].sudo()._owned_checkout(
                data.get("id"), request.env.user,
            )
            checkout._verify()
        except UserError as error:
            return make_json_response(422, str(error))
        if checkout.state == "verified":
            try:
                with request.env.cr.savepoint():
                    self._settle(checkout)
                    checkout.state = "paid"
            except OperationalError:
                raise
            except Exception as error:
                _logger.warning(
                    "Verified HyperPay checkout %s requires accounting review (%s)",
                    checkout.id, type(error).__name__,
                )
        return make_json_response(200, checkout._summary())

    def _settle(self, checkout):
        order = checkout.order_id
        if order:
            request.env.cr.execute("SELECT id FROM sale_order WHERE id = %s FOR UPDATE", [order.id])
            order.invalidate_recordset()
            if (
                order.partner_id != checkout.owner_id.partner_id
                or checkout.order_snapshot != checkout._snapshot(order)
                or checkout.currency_id.compare_amounts(order.amount_total, checkout.amount)
            ):
                raise UserError("The quotation changed after payment.")
            checkout._order_preflight(order)
            result = PortalPayment()._record_payment(order, {
                "payment_type": "hyperpay",
                "transaction_id": checkout.gateway_payment_id,
                "loyalty_type": checkout.loyalty_type,
            }, verified=True)
            if result.get("code") != 200 or result.get("order_confirmation_pending"):
                raise UserError("The quotation could not be confirmed.")
        else:
            topup = request.env["wallet.topup.request"].sudo().browse(checkout.topup_id).exists()
            if not topup:
                raise UserError("The wallet request is missing.")
            request.env.cr.execute("SELECT id FROM wallet_topup_request WHERE id = %s FOR UPDATE", [topup.id])
            topup.invalidate_recordset()
            if (
                topup.partner_id != checkout.owner_id.partner_id.commercial_partner_id
                or topup.state != "pending" or topup.payment_brand != checkout.brand
                or topup.company_id.currency_id != checkout.currency_id
                or checkout.currency_id.compare_amounts(topup.amount, checkout.amount)
            ):
                raise UserError("The wallet request changed after payment.")
            topup._confirm_verified_hyperpay_payment(checkout.gateway_payment_id)
