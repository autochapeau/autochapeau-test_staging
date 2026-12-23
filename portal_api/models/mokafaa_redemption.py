from odoo import fields, models
from odoo.exceptions import UserError


class MokafaaRedemption(models.Model):
    _name = "portal.mokafaa.redemption"
    _description = "Website Mokafaa Wallet Redemption"

    reference = fields.Char(required=True, copy=False, index=True)
    owner_id = fields.Many2one("res.users", required=True, ondelete="restrict")
    company_id = fields.Many2one("res.company", required=True, ondelete="restrict")
    card_id = fields.Many2one("loyalty.card", required=True, ondelete="restrict")
    provider_token = fields.Char(copy=False)
    provider_token_digest = fields.Char(required=True, copy=False)
    provider_reference = fields.Char(copy=False)
    expires_at = fields.Datetime(required=True)
    currency_id = fields.Many2one("res.currency", required=True)
    amount = fields.Monetary()
    redeemed_points = fields.Float()
    exchange_log_id = fields.Many2one("loyalty.exchange.log", ondelete="restrict")
    state = fields.Selection(
        [(state, state) for state in ("ready", "processing", "verified", "review", "declined", "credited")],
        required=True, default="ready",
    )

    _sql_constraints = [
        ("unique_mokafaa_reference", "unique(reference)", "Mokafaa redemption already exists."),
        ("unique_mokafaa_challenge", "unique(provider_token_digest)", "That Mokafaa authorization was already issued."),
        ("unique_mokafaa_payment", "unique(provider_reference)", "That Mokafaa transaction was already recorded."),
    ]

    def init(self):
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS portal_mokafaa_one_open_debit
                ON portal_mokafaa_redemption (owner_id)
                WHERE state IN ('processing', 'verified', 'review')
        """)

    def _credit_verified(self):
        self.ensure_one()
        self.env.cr.execute("SELECT id FROM portal_mokafaa_redemption WHERE id = %s FOR UPDATE", [self.id])
        self.invalidate_recordset()
        if self.state == "credited":
            return self._balance_result()
        if self.state != "verified":
            raise UserError("This redemption has not been confirmed by Mokafaa.")
        partner = self.owner_id.partner_id
        card = self.card_id
        if card.partner_id != partner or card != partner._ensure_wallet_card(self.company_id):
            raise UserError("The customer's wallet changed during redemption.")
        card._portal_wallet_add(self.amount)
        log = self.env["loyalty.exchange.log"].sudo().create({
            "partner_id": partner.id,
            "type": "alrajhi_loyalty_exchange",
            "points": self.redeemed_points,
            "amount": self.amount,
            "card_destination_id": card.id,
        })
        self.write({"state": "credited", "exchange_log_id": log.id})
        return self._balance_result()

    def _balance_result(self):
        return {"wallet_balance": self.card_id.points, "reference": self.reference, "amount": self.amount}
