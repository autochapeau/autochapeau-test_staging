from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class ResPartner(models.Model):
    _inherit = "res.partner"

    loyalty_balance = fields.Float(compute="_compute_loyalty", store=True)
    wallet_balance = fields.Float(compute="_compute_loyalty", store=True)
    loyalty_card_id = fields.Many2one("loyalty.card", compute="_compute_loyalty", store=True)
    wallet_card_id = fields.Many2one("loyalty.card", compute="_compute_loyalty", store=True)
    loyalty_card_ids = fields.One2many("loyalty.card", "partner_id")
    loyalty_exchange_log_ids = fields.One2many("loyalty.exchange.log", "partner_id")

    @api.depends(
        "loyalty_card_ids", "loyalty_card_ids.points", "loyalty_card_ids.program_id.active",
        "loyalty_card_ids.program_id.program_type",
    )
    def _compute_loyalty(self):
        for partner in self:
            # loyalty points
            loyalty_cards = partner.loyalty_card_ids.filtered(
                lambda card: card.program_id.active and card.program_id.program_type == "loyalty"
            )
            loyalty_card_id = loyalty_cards and loyalty_cards[0] or False
            partner.loyalty_card_id = loyalty_card_id
            partner.loyalty_balance = loyalty_card_id and loyalty_card_id.points or 0
            # wallet points
            wallet_cards = partner.loyalty_card_ids.filtered(
                lambda card: card.program_id.active and card.program_id.program_type == "ewallet"
            )
            wallet_card_id = wallet_cards and wallet_cards[0] or False
            partner.wallet_card_id = wallet_card_id
            partner.wallet_balance = wallet_card_id and wallet_card_id.points or 0

    @api.model_create_multi
    def create(self, vals_list):
        partners = super().create(vals_list)
        loyalty_obj = self.env["loyalty.card"]
        company_id = self.env.company
        programs = company_id.loyalty_program_id | company_id.wallet_program_id
        values = [
            {"program_id": program.id, "partner_id": partner.id, "points": 0}
            for partner in partners for program in programs
        ]
        if values:
            loyalty_obj.sudo().with_context(
                loyalty_no_mail=True, tracking_disable=True
            ).create(values)
        return partners

    def _ensure_wallet_card(self, company):
        self.ensure_one()
        partner = self.sudo().with_company(company)
        card = partner.wallet_card_id
        if not card:
            # Serialize provisioning for existing customers with no wallet.
            partner.env.cr.execute("UPDATE res_partner SET write_date = write_date WHERE id = %s", [partner.id])
            partner.invalidate_recordset(["wallet_card_id"])
            card = partner.wallet_card_id
        if card:
            if card.program_id.company_id and card.program_id.company_id != company:
                raise UserError(_("The customer wallet belongs to another company."))
            return card

        program = company.sudo().wallet_program_id
        if not program:
            program = partner.env["loyalty.program"].search([
                ("program_type", "=", "ewallet"),
                ("active", "=", True),
                ("company_id", "in", [False, company.id]),
            ], limit=2)
        if (
            len(program) != 1 or not program.active or program.program_type != "ewallet"
            or (program.company_id and program.company_id != company)
        ):
            raise UserError(_("Set one active eWallet program for this company."))
        return partner.env["loyalty.card"].with_context(
            loyalty_no_mail=True, tracking_disable=True,
        ).create({"program_id": program.id, "partner_id": partner.id, "points": 0})

    def exchange_loyalty_points_to_wallet(self, points=0):
        self.ensure_one()
        self.check_access_rights("write")
        if not self._filter_access_rules_python("write"):
            raise self.env["ir.rule"]._make_access_error("write", self)
        # use the value of discount in  the first reword in the program linked to partner loyalty card
        if not self.loyalty_card_id:
            raise UserError(_("No Loyalty card found for this customer"))
        self.env.cr.execute("SELECT id FROM loyalty_card WHERE id = %s FOR UPDATE", [self.loyalty_card_id.id])
        self.loyalty_card_id.invalidate_recordset(["points"])
        reward_id = self.loyalty_card_id.program_id.reward_ids[0]
        exchange_points = points
        if not exchange_points:
            exchange_points = self.loyalty_card_id.points
        if not isfinite(exchange_points) or not 0 < exchange_points <= self.loyalty_card_id.points:
            raise UserError(_("No points to exchange"))
        wallet = self._ensure_wallet_card(self.env.company)
        amount_wallet = exchange_points * (reward_id.discount)
        wallet._portal_wallet_add(amount_wallet)
        self.loyalty_card_id.points -= exchange_points
        self.env["loyalty.exchange.log"].create({
            "partner_id": self.id,
            "type": "loyalty_exchange",
            "points": points,
            "amount": amount_wallet,
            "card_source_id": self.loyalty_card_id.id,
            "card_destination_id": wallet.id,
        })


class LoyaltyExchangeLog(models.Model):
    _name = "loyalty.exchange.log"
    _description = "Loyalty card log"
    _order = "create_date desc, id desc"

    partner_id = fields.Many2one("res.partner")

    type = fields.Selection(
        [
            ("loyalty_exchange", "Loyalty exchange to Wallet"),
            ("alrajhi_loyalty_exchange", "Alrajhi Loyalty exchange to Wallet"),
            ("qitaf_loyalty_exchange", "Qitaf Loyalty exchange to Wallet"),
            ("yougotagift_loyalty_exchange", "You GotaGift Loyalty exchange to Wallet"),
            ("mylist_loyalty_exchange", "MyList Loyalty exchange to Wallet"),
            ("wallet_transfer_out", "Wallet transfer sent"),
            ("wallet_transfer_in", "Wallet transfer received"),
            ("payment_by_wallet", "Payment by Wallet"),
            ("loyalty_invoice_earn", "Loyalty points from paid invoice"),
        ]
    )
    card_source_id = fields.Many2one("loyalty.card")
    card_destination_id = fields.Many2one("loyalty.card")
    points = fields.Float(required=True)
    amount = fields.Float()
    order_id = fields.Many2one(comodel_name="sale.order", ondelete="cascade")


class LoyaltyCard(models.Model):
    _inherit = "loyalty.card"

    def _portal_wallet_add(self, amount):
        self.ensure_one()
        if not isfinite(amount) or amount <= 0:
            raise UserError(_("Wallet credit must be positive."))
        self.env.cr.execute("SELECT id FROM loyalty_card WHERE id = %s FOR UPDATE", [self.id])
        self.invalidate_recordset(["points"])
        self.sudo().points += amount
