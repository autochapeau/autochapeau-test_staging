from datetime import timedelta
from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models, Command
from odoo.exceptions import ValidationError
from odoo.tools import float_round

from .accounting import _BOOKING_TOKEN


class Rule(models.Model):
    _inherit = 'sales.commission.rule'

    commission_basis = fields.Selection([('invoice', 'Individual invoice sales'),
        ('monthly_target', 'Monthly management — team target value')], required=True, default='invoice')
    management_tier_ids = fields.One2many('sales.commission.management.tier', 'rule_id', copy=True)

    def _category_keys(self):
        self.ensure_one()
        return set() if self.commission_basis == 'monthly_target' else super()._category_keys()

    def _check_management_rule(self):
        for rule in self:
            if rule.date_to and rule.date_to < rule.date_from:
                raise ValidationError(_('Choose a valid management rule date range.'))
            if rule.scope != 'people' or not rule._scope_users():
                raise ValidationError(_('Select the managers as Salespeople for a monthly management rule. Their teams come from Team Leader / Commission Manager assignments.'))
            if rule.calculation_method == 'tiers' and not rule.management_tier_ids:
                raise ValidationError(_('Add management achievement tiers for the monthly target calculation.'))
            if rule.calculation_method == 'fixed' and not 0 <= rule.rate <= 100:
                raise ValidationError(_('Use a management commission percentage between zero and 100.'))
            if rule.active:
                others = self.sudo().search([('id', '!=', rule.id), ('active', '=', True),
                    ('company_id', '=', rule.company_id.id), ('commission_basis', '=', 'monthly_target'),
                    ('date_from', '<=', rule.date_to or '9999-12-31'),
                    '|', ('date_to', '=', False), ('date_to', '>=', rule.date_from)])
                if any(rule._scope_users() & other._scope_users() for other in others):
                    raise ValidationError(_('Monthly management rules for the same manager must not overlap.'))

    @api.constrains('commission_basis', 'management_tier_ids', 'rate', 'scope', 'user_ids', 'active', 'date_from', 'date_to', 'calculation_method')
    def _validate_management_rule(self):
        self.filtered(lambda r: r.commission_basis == 'monthly_target')._check_management_rule()


class ManagementTier(models.Model):
    _name = 'sales.commission.management.tier'
    _description = 'Monthly management target achievement tier'
    _order = 'achievement_from, id'

    rule_id = fields.Many2one('sales.commission.rule', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='rule_id.company_id', store=True)
    achievement_from = fields.Float(required=True, digits=(16, 2))
    achievement_to = fields.Float(digits=(16, 2), help='Zero means unlimited.')
    rate = fields.Float(string='Commission % of team target', required=True, digits=(16, 4))

    @api.constrains('rule_id', 'achievement_from', 'achievement_to', 'rate')
    def _check_bounds(self):
        for tier in self:
            if tier.achievement_from < 0 or (tier.achievement_to and tier.achievement_to < tier.achievement_from) or not 0 <= tier.rate <= 100:
                raise ValidationError(_('Use valid nonnegative management achievement bands and rates between zero and 100.'))
            if any(tier.achievement_from <= (other.achievement_to or float('inf'))
                   and other.achievement_from <= (tier.achievement_to or float('inf'))
                   for other in tier.rule_id.management_tier_ids - tier):
                raise ValidationError(_('Management achievement tiers must not overlap.'))


class Entry(models.Model):
    _inherit = 'sales.commission.entry'

    management_month = fields.Date(readonly=True, index=True)
    management_target_amount = fields.Monetary(string='Management team target base', readonly=True)
    management_sales_amount = fields.Monetary(string='Management team net sales', readonly=True)
    managed_team_ids = fields.Many2many('crm.team', string='Teams included', readonly=True)
    _sql_constraints = [('management_person_month_unique', 'unique(company_id, user_id, management_month)',
                         'Only one monthly management commission is allowed per manager and company.')]

    @api.model
    def _management_month_values(self, rule, user, start, end):
        roots = user.with_company(rule.company_id)._commission_scope_roots().filtered(
            lambda t: not t.company_id or t.company_id == rule.company_id)
        teams = roots._commission_descendants().filtered(lambda t: not t.company_id or t.company_id == rule.company_id)
        target_value = 0.0
        targets = self.env['sales.commission.target'].sudo().search([
            ('company_id', '=', rule.company_id.id), ('team_id', 'in', teams.ids),
            ('month', '<=', end), ('date_end', '>=', start)])
        # Count a parent target once when child targets coexist, including custom periods.
        day = start
        while day <= end:
            current = targets.filtered(lambda t: t.month <= day <= t.date_end)
            current_teams = set(current.team_id.ids)
            for target in current.filtered(lambda t: not set(self._team_parents(t.team_id).ids) & current_teams):
                target_value += target.amount / ((target.date_end - target.month).days + 1)
            day += timedelta(days=1)
        target_value = rule.company_id.currency_id.round(target_value)
        adjustments = self._discount_target_orders(start, end, rule.company_id, teams=teams)
        target_value += sum(adjustments.mapped('commission_discount_target_amount'))
        lines = self.env['account.move.line'].sudo().search([
            ('company_id', '=', rule.company_id.id), ('parent_state', '=', 'posted'),
            ('move_id.move_type', 'in', ['out_invoice', 'out_refund']), ('display_type', '=', 'product'),
            ('is_downpayment', '=', False), ('invoice_date', '>=', start), ('invoice_date', '<=', end),
            ('sale_line_ids.order_id.team_id', 'in', teams.ids)])
        lines = lines.filtered(lambda line: not getattr(line, 'is_service_advance', False)
            and len(line.sale_line_ids.order_id.team_id) == 1 and line.sale_line_ids.order_id.team_id in teams)
        sales = sum(line._commission_net_base() for line in lines)
        achievement = float_round(sales / target_value * 100, precision_digits=2) if target_value else 0
        rate = rule.rate
        if rule.calculation_method == 'tiers':
            tiers = rule.management_tier_ids.filtered(lambda t: t.achievement_from <= achievement
                and (not t.achievement_to or achievement <= t.achievement_to))
            rate = tiers.rate if len(tiers) == 1 else 0
        note = _('Monthly management: commission is calculated on the team target value, not individual invoices.')
        valid = bool(teams and target_value > 0)
        if not valid:
            note = _('Monthly management needs assigned leadership teams and a positive team target for this month.')
        return {
            'entry_kind': 'manager', 'company_id': rule.company_id.id, 'user_id': user.id,
            'team_id': roots.sorted('id')[:1].id, 'managed_team_ids': [Command.set(teams.ids)],
            'date': end, 'management_month': start, 'rule_id': rule.id,
            'base': 0, 'management_target_amount': target_value, 'personal_target': target_value,
            'management_sales_amount': sales, 'achievement_percent': achievement,
            'rate': rate if valid else 0,
            'amount': rule.company_id.currency_id.round(target_value * rate / 100) if valid else 0,
            'status': 'earned' if valid else 'review', 'note': note,
        }

    @api.model
    def _calculate_management_periods(self, company, date_from, date_to):
        Entry = self.sudo()
        today = fields.Date.context_today(self)
        start = fields.Date.to_date(date_from).replace(day=1)
        stop = fields.Date.to_date(date_to)
        while start <= stop:
            end = start + relativedelta(months=1, days=-1)
            if end < today and end <= stop:
                rules = self.env['sales.commission.rule'].sudo().search([
                    ('company_id', '=', company.id), ('commission_basis', '=', 'monthly_target'),
                    ('date_from', '<=', start), '|', ('date_to', '=', False), ('date_to', '>=', end)])
                for rule in rules:
                    for user in rule._scope_users():
                        # Serialize recurring jobs and manual calculations for the same beneficiary.
                        self.env.cr.execute('SELECT id FROM res_users WHERE id=%s FOR UPDATE', [user.id])
                        existing = Entry.search([('company_id', '=', company.id), ('user_id', '=', user.id), ('management_month', '=', start)])
                        if not existing:
                            Entry.create(Entry._management_month_values(rule, user, start, end))
                        elif existing.status == 'review' and not existing.accrual_move_id:
                            existing.write(Entry._management_month_values(rule, user, start, end))
            start += relativedelta(months=1)

    @api.model
    def _close_management_month(self):
        end = fields.Date.context_today(self).replace(day=1) - timedelta(days=1)
        for company in self.env['res.company'].sudo().search([]):
            self.with_company(company)._calculate_management_periods(company, end.replace(day=1), end)

    def _accrue_management_commissions(self):
        for entry in self.sudo().sorted('id'):
            self.env.cr.execute('SELECT id FROM sales_commission_entry WHERE id=%s FOR UPDATE', [entry.id])
            entry.invalidate_recordset(['accrual_move_id'])
            if entry.accrual_move_id or entry.status != 'earned' or entry.currency_id.is_zero(entry.amount):
                continue
            company = entry.company_id
            if not company.commission_accrual_enabled:
                continue
            company._validate_commission_accounts(
                company.commission_journal_id, company.commission_debit_account_id, company.commission_credit_account_id,
            )
            commands = []
            for account, balance in ((company.commission_debit_account_id, entry.amount),
                                     (company.commission_credit_account_id, -entry.amount)):
                commands.append(Command.create({'name': _('Monthly management commission: %s') % entry.user_id.name,
                    'account_id': account.id, 'partner_id': entry.user_id.partner_id.id,
                    'debit': max(balance, 0), 'credit': max(-balance, 0), 'tax_ids': [Command.clear()],
                    'date_maturity': entry.date if account.account_type == 'liability_payable' else False}))
            move = self.env['account.move'].sudo().with_company(company).with_context(commission_booking_token=_BOOKING_TOKEN).create({
                'move_type': 'entry', 'company_id': company.id, 'journal_id': company.commission_journal_id.id,
                'date': entry.date, 'ref': _('Management commission: %(person)s / %(month)s', person=entry.user_id.name, month=entry.management_month),
                'commission_management_entry_id': entry.id, 'commission_debit_snapshot_id': company.commission_debit_account_id.id,
                'commission_credit_snapshot_id': company.commission_credit_account_id.id, 'line_ids': commands,
            })
            move.action_post()
            entry.accrual_move_id = move


class Move(models.Model):
    _inherit = 'account.move'

    commission_management_entry_id = fields.Many2one('sales.commission.entry', readonly=True, copy=False, ondelete='restrict')

    def _is_commission_generated(self):
        return self.filtered(lambda m: m.commission_source_invoice_id or m.commission_management_entry_id or m.commission_month)
