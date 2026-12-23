import re

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request

from .common import authorization_required, make_json_response


class TransferBalanceApi(http.Controller):
    @http.route("/v1/transfer_balance", type="json", auth="none", methods=["POST"])
    @authorization_required
    def v1_transfer_balance(self):
        data = request.httprequest.get_json(silent=True)
        if not isinstance(data, dict):
            return make_json_response(422, "Invalid transfer request.")
        mobile, reference = data.get("mobile"), data.get("reference")
        if not isinstance(mobile, str) or not re.fullmatch(r"5[0-9]{8}", mobile):
            return make_json_response(422, "Enter a valid Saudi mobile number.")
        if not isinstance(reference, str) or not re.fullmatch(r"[a-f0-9-]{36}", reference):
            return make_json_response(422, "A transfer reference is required.")

        user = request.env.user
        partners = request.env["res.partner"].sudo().search([
            ("phone", "in", [mobile, "966" + mobile, "+966" + mobile]),
            ("user_ids.share", "=", True),
        ], limit=2)
        if len(partners) != 1:
            return make_json_response(404, "Recipient could not be identified.")
        recipient = partners.commercial_partner_id
        if recipient == user.partner_id.commercial_partner_id:
            return make_json_response(422, "Choose a different recipient.")

        model = request.env["portal.wallet.redemption"].sudo()
        try:
            with request.env.cr.savepoint():
                amount = float(model._positive_amount(data.get("amount")))
                record, created = model._claim(user, "transfer", reference)
                if not created:
                    if record.state != "credited" or record.amount != amount or record.recipient_id != recipient:
                        raise UserError("Transfer reference does not match this request.")
                    return self._result(record)

                destination = recipient._ensure_wallet_card(user.company_id)
                source = record.card_id
                if source == destination:
                    raise UserError("Choose a different wallet.")
                cards = source | destination
                request.env.cr.execute(
                    "SELECT id FROM loyalty_card WHERE id IN %s ORDER BY id FOR UPDATE", [tuple(cards.ids)],
                )
                cards.invalidate_recordset(["points"])
                if user.company_id.currency_id.compare_amounts(source.points, amount) < 0:
                    raise UserError("Insufficient wallet balance.")
                source.points -= amount
                destination._portal_wallet_add(amount)
                log = request.env["loyalty.exchange.log"].sudo().create({
                    "partner_id": source.partner_id.id, "type": "wallet_transfer_out",
                    "points": amount, "amount": amount,
                    "card_source_id": source.id, "card_destination_id": destination.id,
                })
                request.env["loyalty.exchange.log"].sudo().create({
                    "partner_id": destination.partner_id.id, "type": "wallet_transfer_in",
                    "points": amount, "amount": amount,
                    "card_source_id": source.id, "card_destination_id": destination.id,
                })
                record.write({
                    "state": "credited", "amount": amount, "exchange_log_id": log.id,
                    "recipient_id": recipient.id,
                })
        except UserError as error:
            return make_json_response(422, str(error))
        return self._result(record)

    def _result(self, record):
        return make_json_response(200, {
            "message": "Success", "sender_new_balance": record.card_id.points,
        })
