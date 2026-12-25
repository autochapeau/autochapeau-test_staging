from odoo import _, Command, api, fields, models
from odoo.exceptions import ValidationError


class CrmTeam(models.Model):
    _inherit = "crm.team"

    # Existing leaders stay in user_id for Odoo's single-owner features.
    # Older informational contacts never become approvers implicitly.
    co_leader_ids = fields.Many2many(
        "res.users", "crm_team_co_leader_rel", "team_id", "user_id",
        string="Co-leaders", check_company=True,
    )
    team_leader_ids = fields.Many2many(
        "res.users", string="Team Leaders", compute="_compute_team_leaders",
        inverse="_inverse_team_leaders",
        help="Only the selected leaders can approve this team's discount stage. One approval is enough.",
    )

    @api.depends("user_id", "co_leader_ids")
    def _compute_team_leaders(self):
        for team in self:
            team.team_leader_ids = team.user_id | team.co_leader_ids

    def _inverse_team_leaders(self):
        for team in self:
            selected = team.with_context(active_test=False).team_leader_ids
            if any(selected.mapped("share")):
                raise ValidationError(_("Only internal users can be team leaders."))
            primary = team.user_id if team.user_id in selected else selected[:1]
            values = {"co_leader_ids": [Command.set((selected - primary).ids)]}
            if primary != team.user_id:
                values["user_id"] = primary.id
            team.write(values)

    @api.constrains("co_leader_ids")
    def _check_co_leaders(self):
        for team in self.with_context(active_test=False):
            if any(team.co_leader_ids.mapped("share")):
                raise ValidationError(_("Only internal users can be team leaders."))

    additional_leader_ids = fields.Many2many(
        "res.users", "crm_team_additional_leader_rel", "team_id", "user_id",
        string="Additional Team Leaders",
        check_company=True,
        help="Additional leaders are recorded for this team. This does not grant approval rights or change team membership.",
    )

    @api.constrains("user_id", "additional_leader_ids")
    def _check_additional_leaders(self):
        for team in self.with_context(active_test=False):
            if team.user_id in team.additional_leader_ids:
                raise ValidationError(_("The team leader is already assigned to this team."))
            if any(team.additional_leader_ids.mapped("share")):
                raise ValidationError(_("Only internal users can be team leaders."))
