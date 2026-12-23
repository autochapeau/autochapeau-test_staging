# -*- coding: utf-8 -*-
import json
from math import isfinite

from odoo import http
from odoo.http import request
from odoo.exceptions import UserError
from odoo.addons.portal_api.controllers.common import (
    authorization_required,
    check_params,
    make_json_response,
    make_response,
)

ALLOWED_BRANDS = ("visa", "mada", "applepay", "googlepay", "stc")


class WalletTopupAPI(http.Controller):
    @http.route(
        "/v1/wallet/topup/prepare",
        type="json",
        auth="none",
        csrf=False,
        methods=["POST", "OPTIONS"],
        cors="*",
    )
    @authorization_required
    def v1_wallet_topup_prepare(self):
        data = json.loads(request.httprequest.data or "{}")
        check_required = check_params(data, ["amount", "payment_brand"])
        if check_required:
            return make_json_response(422, check_required)

        try:
            amount = float(data.get("amount"))
        except (TypeError, ValueError):
            return make_json_response(422, {"message": "Invalid amount"})
        if not isfinite(amount) or amount <= 0 or amount != round(amount, 2):
            return make_json_response(422, {"message": "amount must be greater than zero"})

        brand = (data.get("payment_brand") or "").strip().lower()
        if brand not in ALLOWED_BRANDS:
            return make_json_response(
                422,
                {
                    "message": "Invalid payment_brand",
                    "allowed": list(ALLOWED_BRANDS),
                },
            )

        partner = request.env.user.partner_id.commercial_partner_id
        if not partner:
            return make_json_response(400, {"message": "No partner linked to this user"})

        try:
            partner._ensure_wallet_card(request.env.company)
        except UserError as error:
            return make_json_response(422, str(error))

        topup = (
            request.env["wallet.topup.request"]
            .sudo()
            .create(
                {
                    "partner_id": partner.id,
                    "company_id": request.env.company.id,
                    "amount": amount,
                    "payment_brand": brand,
                    "state": "pending",
                }
            )
        )
        return make_json_response(
            200,
            {
                "message": "top-up prepared",
                "topup_id": topup.id,
                "topup_name": topup.name,
                "amount": topup.amount,
                "payment_brand": topup.payment_brand,
                "wallet_balance": partner.wallet_balance,
            },
        )

    @http.route("/v1/wallet/topup/confirm", type="json", auth="none", csrf=False, methods=["POST"])
    @authorization_required
    def v1_wallet_topup_confirm(self):
        return make_json_response(422, "Confirm HyperPay payments through the checkout.")

    @http.route(
        "/v1/wallet/topup/brands",
        type="http",
        auth="none",
        csrf=False,
        methods=["GET", "OPTIONS"],
        cors="*",
    )
    @authorization_required
    def v1_wallet_topup_brands(self):
        """List supported payment brands for website UI."""
        brands = [
            {"code": "visa", "name": "Visa", "hyperpay_brands": "VISA MASTER"},
            {"code": "mada", "name": "Mada", "hyperpay_brands": "MADA"},
            {"code": "applepay", "name": "Apple Pay", "hyperpay_brands": "APPLEPAY"},
            {"code": "googlepay", "name": "Google Pay", "hyperpay_brands": "GOOGLEPAY"},
            {"code": "stc", "name": "STC Pay", "hyperpay_brands": "STC_PAY"},
        ]
        return make_response(200, {"brands": brands})
