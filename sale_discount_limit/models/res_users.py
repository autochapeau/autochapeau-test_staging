from odoo import api, fields, models


class ResUsers(models.Model):
    _inherit = "res.users"

    sale_discount_limit_ids = fields.Many2many(
        "sale.discount.limit", "sale_discount_limit_user_rel", "user_id", "limit_id",
        context={"active_test": False},
    )

    sale_max_discount_percent = fields.Float(
        string="Max Sale Discount (%)", compute="_compute_sale_max_discount_percent",
    )

    @api.depends_context("company")
    @api.depends("crm_team_member_ids.active", "crm_team_ids.discount_level")
    def _compute_sale_max_discount_percent(self):
        for user in self:
            user.sale_max_discount_percent = user._get_max_sale_discount_percent()

    def _discount_teams(self, company):
        return self.sudo().with_context(active_test=True).crm_team_ids.filtered(
            lambda t: t.active and t.discount_level and (not t.company_id or t.company_id == company)
        )

    def _get_max_sale_discount_percent(self):
        self.ensure_one()
        levels, legacy = self.env["sale.discount.limit"]._rules_for(self.env.company)
        if levels:
            team = self._discount_teams(self.env.company)[:1]
            return levels.get(team.discount_level, 0.0)
        return max(legacy.filtered(lambda r: self in r.user_ids).mapped("max_discount_percent"), default=0.0)
