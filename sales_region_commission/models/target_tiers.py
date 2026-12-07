from datetime import timedelta
from dateutil.relativedelta import relativedelta

from odoo import _, api, Command, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import float_round


class Target(models.Model):
    _inherit = "sales.commission.target"
    _description = "Sales target period"

    period_type = fields.Selection([("month", "Monthly"), ("quarter", "Quarterly"),
        ("half", "Half-yearly"), ("year", "Yearly"), ("custom", "Custom date range")], required=True, default="month")
    date_end = fields.Date(string="Date To", compute="_compute_date_end", store=True, precompute=True, copy=False,
        readonly=False, required=True,
        help="Calendar periods calculate their end automatically. Custom date ranges allow any inclusive start and end dates.")
    member_target_ids = fields.One2many("sales.commission.target.member", "target_id", copy=True)
    notes = fields.Text(string="Notes")

    def copy(self, default=None):
        self.ensure_one()
        default = dict(default or {})
        period = default.get('period_type', self.period_type)
        company = default.get('company_id', self.company_id.id)
        team = default.get('team_id', self.team_id.id)
        span = self.date_end - self.month
        if 'month' not in default:
            lengths = {'month': 1, 'quarter': 3, 'half': 6, 'year': 12}
            if period == 'custom':
                start = self.date_end + timedelta(days=1)
            else:
                length = lengths[period]
                start = self.month.replace(day=1, month=((self.month.month - 1) // length) * length + 1)
                start += relativedelta(months=length)
            while True:
                end = start + span if period == 'custom' else start + relativedelta(months=length, days=-1)
                overlap = self.sudo().search([('company_id', '=', company), ('team_id', '=', team),
                    ('month', '<=', end), ('date_end', '>=', start)], order='date_end desc', limit=1)
                if not overlap:
                    break
                start = overlap.date_end + timedelta(days=1) if period == 'custom' else start + relativedelta(months=length)
            default['month'] = start
            if period == 'custom':
                default.setdefault('date_end', end)
        elif period == 'custom' and 'date_end' not in default:
            default['date_end'] = fields.Date.to_date(default['month']) + span
        return super().copy(default)

    @api.depends("month", "period_type")
    def _compute_date_end(self):
        lengths = {"month": 1, "quarter": 3, "half": 6, "year": 12}
        for target in self:
            if target.period_type == 'custom':
                target.date_end = target.date_end or target.month
            else:
                target.date_end = target.month + relativedelta(months=lengths[target.period_type], days=-1) if target.month else False

    @api.onchange("period_type")
    def _onchange_period_type(self):
        lengths = {"month": 1, "quarter": 3, "half": 6, "year": 12}
        for target in self:
            if target.month and target.period_type != 'custom':
                length = lengths[target.period_type]
                target.month = target.month.replace(day=1, month=((target.month.month - 1) // length) * length + 1)

    @api.constrains("month", "period_type", "team_id", "company_id", "date_end")
    def _check_period_overlap(self):
        for target in self:
            self.env.cr.execute("UPDATE crm_team SET write_date=write_date WHERE id=%s", [target.team_id.id])
            starts = {"month": range(1, 13), "quarter": (1, 4, 7, 10), "half": (1, 7), "year": (1,)}
            if not target.month or not target.date_end or target.date_end < target.month:
                raise ValidationError(_("Date To must be on or after Date From."))
            if target.period_type != 'custom':
                if target.month.day != 1 or target.month.month not in starts[target.period_type]:
                    raise ValidationError(_("Start the target on the first day and first month of its calendar period."))
                lengths = {'month': 1, 'quarter': 3, 'half': 6, 'year': 12}
                if target.date_end != target.month + relativedelta(months=lengths[target.period_type], days=-1):
                    raise ValidationError(_("Calendar period ends are automatic. Select Custom date range to enter your own dates."))
            if self.sudo().search_count([("id", "!=", target.id), ("team_id", "=", target.team_id.id),
                ("company_id", "=", target.company_id.id), ("month", "<=", target.date_end), ("date_end", ">=", target.month)]):
                raise ValidationError(_("Target periods for the same team must not overlap."))

    def action_distribute_members(self):
        self.check_access_rights("write")
        self.check_access_rule("write")
        for target in self:
            users = (target.team_id.member_ids | target.team_id.user_id | target.team_id.commission_manager_id).filtered(
                lambda user: user.active and target.company_id in user.company_ids)
            if not users:
                raise ValidationError(_("Add active team members or a team manager before distributing the target."))
            users = users.sorted("id")
            share = target.currency_id.round(target.amount / len(users))
            existing = {member.user_id.id: member for member in target.member_target_ids}
            commands = []
            remaining = target.amount
            for index, user in enumerate(users):
                amount = target.currency_id.round(remaining if index == len(users) - 1 else share)
                remaining -= amount
                member = existing.pop(user.id, False)
                if member:
                    commands.append(Command.update(member.id, {"amount": amount}))
                else:
                    commands.append(Command.create({"user_id": user.id, "amount": amount}))
            commands.extend(Command.delete(member.id) for member in existing.values())
            target.write({"member_target_ids": commands})
        return True


class MemberTarget(models.Model):
    _name = "sales.commission.target.member"
    _description = "Individual share of team target"
    _check_company_auto = True

    target_id = fields.Many2one("sales.commission.target", required=True, ondelete="cascade", check_company=True)
    company_id = fields.Many2one(related="target_id.company_id", store=True)
    currency_id = fields.Many2one(related="target_id.currency_id")
    team_id = fields.Many2one(related="target_id.team_id", store=True)
    user_id = fields.Many2one("res.users", required=True, check_company=True)
    amount = fields.Monetary(required=True)
    _sql_constraints = [("target_user_unique", "unique(target_id, user_id)", "A member can have only one share per target.")]

    @api.constrains("amount", "user_id", "target_id")
    def _check_share(self):
        for share in self:
            if share.amount < 0:
                raise ValidationError(_("An individual target cannot be negative."))
            users = share.team_id.member_ids | share.team_id.user_id | share.team_id.commission_manager_id
            if share.user_id not in users:
                raise ValidationError(_("Allocate the target to a team member or manager."))


class Tier(models.Model):
    _name = "sales.commission.tier"
    _description = "Commission rate by target achievement"
    _order = "achievement_from, id"

    rule_id = fields.Many2one("sales.commission.rule", required=True, ondelete="cascade")
    company_id = fields.Many2one(related="rule_id.company_id", store=True)
    achievement_from = fields.Float(string="Achievement From %", digits=(16, 2), required=True)
    achievement_to = fields.Float(string="Achievement To %", digits=(16, 2), help="Zero means no upper limit.")
    rate = fields.Float(string="Commission %", digits=(16, 4), required=True)
    kind = fields.Selection([('product', 'Product category'), ('service', 'Service category')],
                            string='Category Type', help='Empty on legacy tiers: use the category on the rule.')
    category_id = fields.Many2one('product.category', string='Product Category')
    service_category_id = fields.Many2one('commission.category', string='Service Category')

    def init(self):
        self.env.cr.execute('''UPDATE sales_commission_tier tier
            SET kind = rule.kind, category_id = rule.category_id, service_category_id = rule.service_category_id
            FROM sales_commission_rule rule WHERE tier.rule_id = rule.id AND tier.kind IS NULL''')

    @api.onchange('kind')
    def _onchange_kind(self):
        if self.kind == 'service':
            self.category_id = False
        else:
            self.service_category_id = False

    def _category_key(self):
        self.ensure_one()
        kind = self.kind or self.rule_id.kind
        category = (self.category_id if kind == 'product' else self.service_category_id) if self.kind else (
            self.rule_id.category_id if kind == 'product' else self.rule_id.service_category_id)
        return kind, category.id

    @api.constrains("rule_id", "achievement_from", "achievement_to", "rate", "kind", "category_id", "service_category_id")
    def _check_tier(self):
        for tier in self:
            if tier.kind and ((tier.kind == 'product' and (not tier.category_id or tier.service_category_id))
                              or (tier.kind == 'service' and (not tier.service_category_id or tier.category_id))):
                raise ValidationError(_("Select only the category matching the tier type."))
            if not tier._category_key()[1]:
                raise ValidationError(_("Select a category for the achievement tier."))
            if tier.achievement_from < 0 or (tier.achievement_to and tier.achievement_to < tier.achievement_from) or not 0 <= tier.rate <= 100:
                raise ValidationError(_("Use non-negative achievement bounds and a commission rate between 0 and 100."))
            others = tier.rule_id.sudo().tier_ids - tier
            upper = tier.achievement_to or float("inf")
            if any(tier._category_key() == other._category_key()
                   and tier.achievement_from <= (other.achievement_to or float("inf")) and other.achievement_from <= upper for other in others):
                raise ValidationError(_("Achievement tiers for the same category must not overlap."))
        self.rule_id._check_rule()
        self.rule_id._check_target_bonus_tiers()


class Rule(models.Model):
    _inherit = "sales.commission.rule"

    tier_ids = fields.One2many("sales.commission.tier", "rule_id", copy=True)
    apply_target_bonus = fields.Boolean(
        string="Automatic Over-target Bonus", default=True,
        help="Use base commission rates with tiers covering the bonus range (To = 0 is unlimited): "
             "add 25% at 135%–150% achievement, and 50% above 150%. "
             "Leave disabled when the tier rates already include this bonus. Existing rules retain their configured rates.",
    )
    calculation_method = fields.Selection([('tiers', 'Target achievement tiers'),
        ('fixed', 'Fixed percentage')], string='Calculation method', required=True, default='tiers',
        help='Choose explicitly between target achievement tiers and one fixed category/rate.')

    @api.model_create_multi
    def create(self, vals_list):
        values = []
        for vals in vals_list:
            vals = dict(vals)
            # Existing imports/integrations that submit a fixed category retain
            # their original meaning. The form explicitly sends its chosen mode.
            if 'calculation_method' not in vals:
                has_tiers = any(c[0] in (0, 4) or (c[0] == 6 and c[2]) for c in vals.get('tier_ids', []))
                if has_tiers:
                    vals['calculation_method'] = 'tiers'
                elif vals.get('category_id') or vals.get('service_category_id'):
                    vals['calculation_method'] = 'fixed'
            values.append(vals)
        return super().create(values)

    def write(self, vals):
        vals = dict(vals)
        if 'calculation_method' not in vals and any(
                c[0] in (0, 4) or (c[0] == 6 and c[2]) for c in vals.get('tier_ids', [])):
            # Backward-compatible imports that add tiers already mean tiered rates.
            vals['calculation_method'] = 'tiers'
        return super().write(vals)

    apply_discount_adjustment = fields.Boolean(string="Apply Customer Discount Adjustment",
        help="Apply the configured category bands using the invoice discount. With no configured bands, existing rules use their line-discount adjustment.")
    personal_target = fields.Monetary(string="Selected Period Target Total", compute="_compute_personal_target", currency_field="currency_id",
        help="Full individual target shares overlapping Date From / Date To, without proration. If Date To is empty, show targets covering Date From. Each invoice still uses its own target period.")
    currency_id = fields.Many2one(related="company_id.currency_id")

    @api.constrains("apply_target_bonus", "calculation_method", "tier_ids")
    def _check_target_bonus_tiers(self):
        for rule in self:
            if rule.commission_basis == 'invoice' and rule.apply_target_bonus and rule.calculation_method == 'tiers' and any(
                    tier.achievement_from >= 135 for tier in rule.tier_ids):
                raise ValidationError(_(
                    "Automatic over-target bonus requires base-rate tiers. Remove the explicit "
                    "135% and above bonus tiers, or disable Automatic Over-target Bonus to keep their final rates."
                ))

    def _target_bonus_multiplier(self, achievement):
        self.ensure_one()
        if not self.apply_target_bonus or self.calculation_method != 'tiers':
            return 1.0
        if achievement > 150:
            return 1.5
        if achievement >= 135:
            return 1.25
        return 1.0

    @api.depends("user_id", "user_ids", "scope", "team_id", "company_id", "date_from", "date_to")
    @api.depends_context('uid')
    def _compute_personal_target(self):
        for rule in self:
            if not rule.date_from:
                rule.personal_target = 0
                continue
            end = rule.date_to or rule.date_from
            domain = [("company_id", "=", rule.company_id.id),
                ("target_id.month", "<=", end), ("target_id.date_end", ">=", rule.date_from)]
            domain += [("team_id", "=", rule.team_id.id)] if rule.scope == 'team' else [("user_id", "in", rule._scope_users().ids)]
            shares = self.env["sales.commission.target.member"].search(domain)
            rule.personal_target = sum(shares.mapped("amount"))

    def _rate_for_invoice_line(self, line, team, date):
        self.ensure_one()
        # A shared rule must use the invoice's salesperson, never its legacy owner.
        user = line.sale_line_ids.order_id.user_id
        if len(user) != 1:
            return False, 0, 0, _("The invoice line needs one identifiable salesperson.")
        rate = self.rate
        achievement, personal_target = 0, 0
        if self.calculation_method == 'tiers':
            if not self.tier_ids:
                return False, 0, 0, _("Add achievement tiers before calculating this rule.")
            shares = self.env["sales.commission.target.member"].sudo().search([
                ("user_id", "=", user.id), ("team_id", "=", team.id), ("company_id", "=", self.company_id.id),
                ("target_id.month", "<=", date), ("target_id.date_end", ">=", date)])
            if len(shares) != 1 or shares.amount <= 0:
                return False, 0, 0, _("A tiered rule needs one positive individual target for this team and invoice date.")
            target = shares.target_id
            if not target.currency_id.is_zero(sum(target.member_target_ids.mapped("amount")) - target.amount):
                return False, 0, 0, _("Individual target shares must add up to the team target.")
            # Updating the locked row also makes concurrent repeatable-read sessions retry.
            self.env.cr.execute("UPDATE sales_commission_target SET write_date=write_date WHERE id=%s", [target.id])
            lines = self.env["account.move.line"].sudo().search([
                ("company_id", "=", self.company_id.id), ("parent_state", "=", "posted"),
                ("move_id.move_type", "in", ["out_invoice", "out_refund"]), ("display_type", "=", "product"),
                ("is_downpayment", "=", False), ("invoice_date", ">=", target.month), ("invoice_date", "<=", target.date_end),
                ("sale_line_ids.order_id.user_id", "=", user.id), ("sale_line_ids.order_id.team_id", "=", team.id)])
            lines = lines.filtered(lambda item: not getattr(item, "is_service_advance", False)
                and item.sale_line_ids.order_id.user_id == user and item.sale_line_ids.order_id.team_id == team)
            personal_target = shares.effective_amount
            achievement = float_round(sum(item._commission_net_base() for item in lines) / personal_target * 100, precision_digits=2)
            product = line.product_id
            kind = 'service' if product.detailed_type == 'service' else 'product'
            category = product.commission_category_id if kind == 'service' else product.categ_id
            tiers = self.tier_ids.filtered(lambda tier: tier._category_key() == (kind, category.id)
                and tier.achievement_from <= achievement
                and (not tier.achievement_to or achievement <= tier.achievement_to))
            rate = (tiers.rate if len(tiers) == 1 else 0) * self._target_bonus_multiplier(achievement)
        if self.apply_discount_adjustment and float_round(line.discount, precision_digits=2) < 0:
            return False, achievement, personal_target, _("Negative customer discounts require commission review.")
        return rate, achievement, personal_target, False


class Entry(models.Model):
    _inherit = "sales.commission.entry"

    achievement_percent = fields.Float(readonly=True, digits=(16, 2))
    personal_target = fields.Monetary(readonly=True)
