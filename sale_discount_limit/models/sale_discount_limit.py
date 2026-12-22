from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from .team import LEVELS


class SaleDiscountLimit(models.Model):
    _name = "sale.discount.limit"
    _description = "Sale Discount Limit"
    _order = "max_discount_percent desc, id"

    discount_level = fields.Selection(LEVELS, string="Type Level")
    name = fields.Char(
        string="Description",
        help="Optional label, e.g. Salespersons 10%.",
    )
    user_ids = fields.Many2many(
        "res.users",
        "sale_discount_limit_user_rel",
        "limit_id",
        "user_id",
        string="Users",
        domain="[('share', '=', False)]",
    )
    max_discount_percent = fields.Float(
        string="Max Discount (%)",
        required=True,
        default=10.0,
        help="Maximum discount percentage these users may apply on sale order lines.",
    )
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        default=lambda self: self.env.company,
    )
    active = fields.Boolean(default=True)

    @api.onchange("discount_level")
    def _onchange_discount_level(self):
        if self.discount_level:
            self.max_discount_percent = {
                "rep": 0, "branch": 15, "region": 20, "contracts": 100, "director": 100,
            }[self.discount_level]

    @api.constrains("max_discount_percent")
    def _check_max_discount_percent(self):
        for rule in self:
            if rule.max_discount_percent < 0 or rule.max_discount_percent > 100:
                raise ValidationError(_(
                    "Max Discount (%) must be between 0 and 100."
                ))

    @api.constrains("user_ids", "discount_level", "company_id", "active")
    def _check_configuration(self):
        for rule in self:
            if not rule.user_ids and not rule.discount_level:
                raise ValidationError(_("Select a Type Level or legacy users."))
            if rule.active and rule.discount_level and self.sudo().search_count([
                ("id", "!=", rule.id), ("discount_level", "=", rule.discount_level),
                ("company_id", "=", rule.company_id.id),
            ]):
                raise ValidationError(_("Only one active limit per level and company is allowed."))

    @api.model
    def _rules_for(self, company):
        rules = self.sudo().search([("company_id", "in", [False, company.id]), ("active", "=", True)])
        levels = {r.discount_level: r.max_discount_percent for r in rules if r.discount_level}
        levels.update({r.discount_level: r.max_discount_percent for r in rules if r.discount_level and r.company_id})
        return levels, rules.filtered(lambda r: not r.discount_level)

    def write(self, vals):
        companies = self.company_id
        shared = any(not rule.company_id for rule in self)
        result = super().write(vals)
        if {"max_discount_percent", "active", "discount_level", "company_id", "user_ids"}.intersection(vals):
            domain = [("state", "in", ["draft", "sent"]), "|", "|",
                      ("order_line.discount", ">", 0), ("order_line.price_unit", "<", 0),
                      ("discount_decisions", "!=", False)]
            if not shared and all(rule.company_id for rule in self):
                domain.append(("company_id", "in", (companies | self.company_id).ids))
            self.env["sale.order"].sudo().search(domain)._refresh_discount_configuration()
        return result

    def name_get(self):
        result = []
        for rule in self:
            users = ", ".join(rule.user_ids.mapped("name")[:3])
            if len(rule.user_ids) > 3:
                users = _("%s and others") % users
            label = rule.name or dict(LEVELS).get(rule.discount_level) or users or _("Discount Limit")
            result.append((
                rule.id,
                "%s (%s%%)" % (label, rule.max_discount_percent),
            ))
        return result
