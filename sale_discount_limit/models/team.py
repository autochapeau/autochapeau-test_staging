from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

LEVELS = [
    ("rep", "Branch Salesperson"),
    ("branch", "Branch Manager"),
    ("region", "Regional Manager"),
    ("contracts", "Contracts Manager"),
    ("director", "Kingdom Sales Director"),
]
STAGES = ("branch", "region", "director")


class CrmTeam(models.Model):
    _inherit = "crm.team"

    discount_level = fields.Selection(LEVELS, string="Type Level")
    discount_by_salesperson = fields.Boolean(
        string="Route by salesperson's branch",
        help="Use the member's unique branch approval chain for cross-branch teams.",
    )
    discount_branch_id = fields.Many2one("crm.team", string="Branch approval team",
                                         domain="[('discount_level', '=', 'branch')]")
    discount_region_id = fields.Many2one("crm.team", string="Regional approval team",
                                         domain="[('discount_level', '=', 'region')]")
    discount_director_id = fields.Many2one("crm.team", string="Sales director team",
                                           domain="[('discount_level', '=', 'director')]")

    @api.constrains("discount_level", "company_id", "active")
    def _check_discount_members(self):
        self.sudo().crm_team_member_ids._check_discount_members()

    def _refresh_discount_orders(self):
        if not self or not self.env.ref("sale_discount_limit.activity_discount_approval", raise_if_not_found=False):
            return
        orders = self.env["sale.order"].sudo().search([
            ("state", "in", ["draft", "sent"]),
            "|", ("team_id.discount_by_salesperson", "=", True),
            "|", "|", "|", ("team_id", "in", self.ids),
            ("team_id.discount_branch_id", "in", self.ids),
            ("team_id.discount_region_id", "in", self.ids),
            ("team_id.discount_director_id", "in", self.ids),
            "|", "|", ("order_line.discount", ">", 0), ("order_line.price_unit", "<", 0),
            ("discount_decisions", "!=", False),
        ])
        orders._refresh_discount_configuration()

    def write(self, vals):
        result = super().write(vals)
        if {"user_id", "co_leader_ids", "discount_level", "discount_by_salesperson", "discount_branch_id", "discount_region_id", "discount_director_id",
                "company_id", "active"}.intersection(vals):
            self._refresh_discount_orders()
        return result


class CrmTeamMember(models.Model):
    _inherit = "crm.team.member"

    @api.constrains("user_id", "crm_team_id", "active")
    def _check_discount_members(self):
        for user in self.sudo().with_context(active_test=True).user_id:
            teams = user.crm_team_ids.filtered(lambda t: t.active and t.discount_level)
            for team in teams:
                if any(other.discount_level != team.discount_level and (
                        not team.company_id or not other.company_id or team.company_id == other.company_id
                ) for other in teams):
                    raise ValidationError(_("Conflicting discount levels for %s in the same company.", user.name))

    @api.model_create_multi
    def create(self, vals_list):
        members = super().create(vals_list)
        members.crm_team_id.filtered("discount_level")._refresh_discount_orders()
        return members

    def write(self, vals):
        teams = self.crm_team_id
        result = super().write(vals)
        if {"user_id", "crm_team_id", "active"}.intersection(vals):
            (teams | self.crm_team_id).filtered("discount_level")._refresh_discount_orders()
        return result

    def unlink(self):
        teams = self.crm_team_id.filtered("discount_level")
        result = super().unlink()
        teams._refresh_discount_orders()
        return result
