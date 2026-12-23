import re
from decimal import Decimal

from psycopg2 import errors

from odoo import api, fields, models
from odoo.exceptions import UserError


class WalletRedemption(models.Model):
    _name = "portal.wallet.redemption"
    _description = "Website Wallet Redemption"

    provider = fields.Selection(
        [(kind, kind) for kind in ("mylist", "yougotagift", "qitaf", "loyalty", "transfer")],
        required=True,
    )
    reference = fields.Char(required=True, copy=False)
    owner_id = fields.Many2one("res.users", required=True, ondelete="restrict")
    card_id = fields.Many2one("loyalty.card", required=True, ondelete="restrict")
    provider_reference = fields.Char(copy=False)
    phone = fields.Char(copy=False)
    recipient_id = fields.Many2one("res.partner", ondelete="restrict")
    expires_at = fields.Datetime(copy=False)
    amount = fields.Float()
    exchange_log_id = fields.Many2one("loyalty.exchange.log", ondelete="restrict")
    state = fields.Selection(
        [(state, state) for state in ("ready", "processing", "verified", "review", "credited")],
        default="processing", required=True,
    )

    _sql_constraints = [
        ("unique_reference", "unique(provider, reference)", "Redemption already exists."),
        ("unique_provider_payment", "unique(provider, provider_reference)", "Provider payment already credited."),
    ]

    @api.model
    def _claim(self, user, provider, reference):
        record = self.search([("provider", "=", provider), ("reference", "=", reference)], limit=1)
        if record:
            if record.owner_id != user:
                raise UserError("Redemption unavailable.")
            return record, False
        card = user.partner_id._ensure_wallet_card(user.company_id)
        if user.company_id.currency_id.name != "SAR":
            raise UserError("A SAR wallet is required.")
        try:
            with self.env.cr.savepoint():
                record = self.create({
                    "provider": provider, "reference": reference,
                    "owner_id": user.id, "card_id": card.id,
                })
        except errors.UniqueViolation as error:
            if error.diag.constraint_name != "portal_wallet_redemption_unique_reference":
                raise
            raise UserError("Redemption is already being processed. Check again.") from None
        return record, True

    @api.model
    def _positive_amount(self, raw):
        value = str(raw)
        if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", value):
            raise UserError("Enter a valid positive amount.")
        amount = Decimal(value)
        if amount <= 0:
            raise UserError("Enter a valid positive amount.")
        return amount

    def _store_verified(self, amount, provider_reference=None):
        self.ensure_one()
        if self.state != "processing":
            raise UserError("Redemption is not pending verification.")
        try:
            with self.env.cr.savepoint():
                self.write({
                    "state": "verified", "amount": float(self._positive_amount(amount)),
                    "provider_reference": provider_reference or False,
                })
        except errors.UniqueViolation as error:
            if error.diag.constraint_name != "portal_wallet_redemption_unique_provider_payment":
                raise
            raise UserError("The provider payment is already linked to a redemption.") from None

    def _credit(self, amount, log_type):
        self.ensure_one()
        self.env.cr.execute("SELECT id FROM portal_wallet_redemption WHERE id = %s FOR UPDATE", [self.id])
        self.invalidate_recordset()
        if self.state == "credited":
            return
        if self.state != "verified" or self.exchange_log_id:
            raise UserError("Redemption is not available for settlement.")
        card = self.owner_id.partner_id._ensure_wallet_card(self.owner_id.company_id)
        if card != self.card_id:
            raise UserError("The customer's wallet changed during redemption.")
        card._portal_wallet_add(float(self._positive_amount(amount)))
        log = self.env["loyalty.exchange.log"].sudo().create({
            "partner_id": card.partner_id.id, "type": log_type,
            "points": float(amount), "amount": float(amount), "card_destination_id": card.id,
        })
        self.write({"state": "credited", "exchange_log_id": log.id, "amount": float(amount)})

    def _result(self):
        self.ensure_one()
        return {"wallet_balance": self.card_id.points, "amount": self.amount}
