from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class TargetMember(models.Model):
    _inherit = 'sales.commission.target.member'

    fixed_monthly_commission = fields.Monetary(
        string='Fixed Monthly Commission',
        help='Amount earned for every completed calendar month whose last day is covered by this target, regardless of sales or achievement.',
    )

    @api.constrains('fixed_monthly_commission')
    def _check_fixed_monthly_commission(self):
        if any(member.fixed_monthly_commission < 0 for member in self):
            raise ValidationError(_('Fixed monthly commission cannot be negative.'))


class Entry(models.Model):
    _inherit = 'sales.commission.entry'

    entry_kind = fields.Selection(selection_add=[('fixed', 'Fixed monthly commission')], ondelete={'fixed': 'cascade'})
    fixed_month = fields.Date(string='Fixed Commission Month', readonly=True, copy=False, index=True)
    fixed_target_id = fields.Many2one('sales.commission.target', string='Sales Target', readonly=True, copy=False, ondelete='set null')
    fixed_analytic_account_id = fields.Many2one('account.analytic.account', readonly=True, copy=False, ondelete='set null')

    _sql_constraints = [
        ('fixed_person_month_unique', 'unique(company_id, user_id, fixed_month)',
         'Only one fixed commission is allowed per salesperson, company and month.'),
    ]

    @api.model
    def _calculate_fixed_periods(self, company, date_from, date_to):
        month = fields.Date.to_date(date_from).replace(day=1)
        last_date = min(fields.Date.to_date(date_to), fields.Date.context_today(self) - relativedelta(days=1))
        month_end = month + relativedelta(months=1, days=-1)
        while month_end <= last_date:
            self._sync_fixed_month(company, month, month_end)
            month += relativedelta(months=1)
            month_end = month + relativedelta(months=1, days=-1)

    @api.model
    def _sync_fixed_month(self, company, month, month_end):
        Entry = self.sudo()
        domain = [('company_id', '=', company.id), ('fixed_month', '=', month)]
        members = self.env['sales.commission.target.member'].sudo().search([
            ('company_id', '=', company.id), ('fixed_monthly_commission', '>', 0),
            ('target_id.month', '<=', month_end), ('target_id.date_end', '>=', month_end),
        ])
        if not members and not Entry.search_count(domain):
            return

        # Serialize preview and booking when they generate the same monthly entitlement.
        self.env.cr.execute('UPDATE res_company SET write_date = write_date WHERE id = %s', [company.id])
        existing = Entry.search(domain)
        pending = existing.filtered(lambda entry: not entry.commission_booking_month and not entry.accrual_move_id)
        by_user = {entry.user_id.id: entry for entry in pending}
        booked_users = (existing - pending).user_id
        seen_users = set()
        for member in members:
            user = member.user_id
            if user in booked_users:
                continue
            amount = company.currency_id.round(member.fixed_monthly_commission)
            if not amount:
                continue
            if user.id in seen_users:
                raise ValidationError(_(
                    '%(person)s has a fixed commission in more than one target for %(month)s. Keep one amount for this month.',
                    person=user.display_name, month=month.strftime('%Y-%m'),
                ))
            seen_users.add(user.id)
            analytic = getattr(member.team_id, 'sales_analytic_account_id', False)
            values = {
                'entry_kind': 'fixed', 'fixed_month': month, 'fixed_target_id': member.target_id.id,
                'company_id': company.id, 'user_id': user.id, 'team_id': member.team_id.id,
                'fixed_analytic_account_id': analytic.id if analytic else False,
                'date': month_end, 'amount': amount, 'status': 'earned',
            }
            entry = by_user.pop(user.id, False)
            if entry:
                entry.write(values)
            else:
                Entry.create(values)
        Entry.browse([entry.id for entry in by_user.values()]).unlink()
