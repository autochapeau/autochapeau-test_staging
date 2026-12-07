from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError, UserError


_BOOKING_TOKEN = object()
_ACCOUNTING_GROUP = 'account.group_account_manager'
_ACCRUAL_SETTINGS = (
    'commission_accrual_enabled',
    'commission_journal_id',
    'commission_debit_account_id',
    'commission_credit_account_id',
    'agency_commission_accrual_enabled',
    'agency_commission_journal_id',
    'agency_commission_debit_account_id',
    'agency_commission_credit_account_id',
)
_MOVE_LINK_FIELDS = {
    'commission_management_entry_id', 'commission_source_invoice_id',
    'commission_debit_snapshot_id', 'commission_credit_snapshot_id',
    'commission_reversed_by_id', 'commission_is_reversal',
    'commission_month', 'commission_month_partner_id', 'commission_month_kind',
}


class Company(models.Model):
    _inherit = 'res.company'

    commission_accrual_enabled = fields.Boolean(string='Enable monthly sales commission accruals', groups='account.group_account_manager')
    commission_journal_id = fields.Many2one('account.journal', string='Commission journal', check_company=True, groups='account.group_account_manager')
    commission_debit_account_id = fields.Many2one('account.account', string='Commission expense (Debit)', check_company=True, groups='account.group_account_manager')
    commission_credit_account_id = fields.Many2one('account.account', string='Commission payable (Credit)', check_company=True, groups='account.group_account_manager')

    agency_commission_accrual_enabled = fields.Boolean(
        string='Enable monthly agency commission accruals', groups=_ACCOUNTING_GROUP)
    agency_commission_journal_id = fields.Many2one(
        'account.journal', string='Agency commission journal', check_company=True, groups=_ACCOUNTING_GROUP)
    agency_commission_debit_account_id = fields.Many2one(
        'account.account', string='Agency commission expense (Debit)', check_company=True, groups=_ACCOUNTING_GROUP)
    agency_commission_credit_account_id = fields.Many2one(
        'account.account', string='Agency commission payable (Credit)', check_company=True, groups=_ACCOUNTING_GROUP)

    def _commission_accounting_settings(self, kind):
        self.ensure_one()
        prefix = 'agency_commission' if kind == 'agency' else 'commission'
        return tuple(self[f'{prefix}_{field}'] for field in (
            'accrual_enabled', 'journal_id', 'debit_account_id', 'credit_account_id',
        ))

    @api.constrains(*_ACCRUAL_SETTINGS)
    def _check_commission_accounting(self):
        for company in self:
            for kind in ('sale', 'agency'):
                enabled, journal, debit, credit = company._commission_accounting_settings(kind)
                if enabled:
                    company._validate_commission_accounts(journal, debit, credit)
            if company.agency_commission_accrual_enabled:
                sales_journal, sales_debit, sales_credit = company._commission_accounting_settings('sale')[1:]
                agency_journal, agency_debit, agency_credit = company._commission_accounting_settings('agency')[1:]
                if agency_journal == sales_journal or agency_debit == sales_debit or agency_credit == sales_credit:
                    raise ValidationError(_('Use a separate journal, expense account and payable account for agency commissions.'))

    def _validate_commission_accounts(self, journal, debit, credit):
        self.ensure_one()
        if not journal or not debit or not credit:
            raise ValidationError(_('Set the commission journal, debit account and credit account before enabling accruals.'))
        if journal.company_id != self or journal.type != 'general' or not journal.active or (
                journal.currency_id and journal.currency_id != self.currency_id):
            raise ValidationError(_('Use an active miscellaneous journal in the same company and company currency.'))
        if debit == credit or any(a.company_id != self or a.deprecated or (
                a.currency_id and a.currency_id != self.currency_id) for a in debit | credit):
            raise ValidationError(_('Use two different, active accounts belonging to this company in company currency.'))
        if not debit.account_type.startswith('expense') or not credit.account_type.startswith('liability'):
            raise ValidationError(_('The debit account must be an expense and the credit account must be a liability/payable account.'))


class Settings(models.TransientModel):
    _inherit = 'res.config.settings'

    commission_accrual_enabled = fields.Boolean(string='Enable monthly sales commission accruals', groups=_ACCOUNTING_GROUP)
    commission_journal_id = fields.Many2one('account.journal', string='Commission journal', groups=_ACCOUNTING_GROUP)
    commission_debit_account_id = fields.Many2one('account.account', string='Commission expense (Debit)', groups=_ACCOUNTING_GROUP)
    commission_credit_account_id = fields.Many2one('account.account', string='Commission payable (Credit)', groups=_ACCOUNTING_GROUP)

    agency_commission_accrual_enabled = fields.Boolean(
        string='Enable monthly agency commission accruals', groups=_ACCOUNTING_GROUP)
    agency_commission_journal_id = fields.Many2one(
        'account.journal', string='Agency commission journal', groups=_ACCOUNTING_GROUP)
    agency_commission_debit_account_id = fields.Many2one(
        'account.account', string='Agency commission expense (Debit)', groups=_ACCOUNTING_GROUP)
    agency_commission_credit_account_id = fields.Many2one(
        'account.account', string='Agency commission payable (Credit)', groups=_ACCOUNTING_GROUP)

    @api.model
    def default_get(self, fields_list):
        defaults = super().default_get(fields_list)
        names = [name for name in _ACCRUAL_SETTINGS if name in fields_list and name not in defaults]
        if names and (self.env.su or self.env.user.has_group(_ACCOUNTING_GROUP)):
            company_id = defaults.get('company_id') or self.env.context.get('default_company_id')
            company = self.env['res.company'].browse(company_id) if company_id else self.env.company
            values = company.read(names, load=None)[0]
            defaults.update({name: values[name] for name in names})
        return defaults

    def set_values(self):
        self.ensure_one()
        super().set_values()
        if self.env.su or self.env.user.has_group(_ACCOUNTING_GROUP):
            company = self.company_id
            values = self.read(list(_ACCRUAL_SETTINGS), load=None)[0]
            current = company.read(list(_ACCRUAL_SETTINGS), load=None)[0]
            changed = {name: values[name] for name in _ACCRUAL_SETTINGS if values[name] != current[name]}
            if changed:
                # Validate the final journal, accounts and switch in one company write.
                company.write(changed)


class Entry(models.Model):
    _inherit = 'sales.commission.entry'

    accrual_move_id = fields.Many2one('account.move', string='Accrual journal entry', readonly=True, copy=False, ondelete='restrict')
    commission_booking_month = fields.Date(readonly=True, copy=False, index=True)
    commission_booked_analytics = fields.Json(readonly=True, copy=False)
    accounting_status = fields.Selection([
        ('review', 'Needs review'), ('zero', 'Zero commission'), ('pending', 'Not booked'),
        ('posted', 'Accrued'), ('netted', 'Netted at month end'),
    ], compute='_compute_accounting_status')

    @api.depends('status', 'amount', 'accrual_move_id.state', 'commission_booking_month')
    def _compute_accounting_status(self):
        for entry in self:
            if entry.status == 'review':
                entry.accounting_status = 'review'
            elif entry.currency_id.is_zero(entry.amount):
                entry.accounting_status = 'zero'
            elif entry.accrual_move_id.sudo().state == 'posted':
                entry.accounting_status = 'posted'
            else:
                entry.accounting_status = 'netted' if entry.commission_booking_month else 'pending'

    @api.model
    def _check_commission_booking_access(self):
        if not self.env.user.has_group(_ACCOUNTING_GROUP) or not self.env.user.has_group('sales_region_commission.group_admin'):
            raise AccessError(_('Both Accounting Administrator and Commission Administrator access are required to book commissions.'))

    def action_accrue(self):
        self._check_commission_booking_access()
        self.check_access_rights('read')
        self.check_access_rule('read')
        managers = self.filtered(lambda entry: entry.entry_kind == 'manager')
        if managers:
            if managers != self:
                raise UserError(_('Select management commissions separately from sales and agency commissions.'))
            if any(not company.sudo().commission_accrual_enabled for company in managers.company_id):
                raise UserError(_('Enable sales commission accruals in Accounting settings first.'))
            managers._accrue_management_commissions()
            return True
        action = self.env['ir.actions.actions']._for_xml_id('sales_region_commission.action_monthly_commission_booking')
        if self:
            months = {date.replace(day=1) for date in self.mapped('date')}
            if len(self.company_id) != 1 or len(months) != 1:
                raise UserError(_('Select commissions from one company and month.'))
            kinds = {'sale' if kind == 'fixed' else kind for kind in self.mapped('entry_kind')}
            action['context'] = {
                'default_company_id': self.company_id.id,
                'default_month': months.pop(),
                'default_kind': kinds.pop() if len(kinds) == 1 else 'both',
            }
        return action


class Move(models.Model):
    _inherit = 'account.move'

    commission_source_invoice_id = fields.Many2one('account.move', readonly=True, copy=False, ondelete='restrict', index=True)
    commission_debit_snapshot_id = fields.Many2one('account.account', readonly=True, copy=False, ondelete='restrict')
    commission_credit_snapshot_id = fields.Many2one('account.account', readonly=True, copy=False, ondelete='restrict')
    commission_reversed_by_id = fields.Many2one('account.move', readonly=True, copy=False, ondelete='restrict')
    commission_is_reversal = fields.Boolean(readonly=True, copy=False)
    commission_account_move_ids = fields.One2many('account.move', 'commission_source_invoice_id', string='Commission accounting entries')

    @api.model_create_multi
    def create(self, vals_list):
        if any(_MOVE_LINK_FIELDS & v.keys() for v in vals_list) and self.env.context.get('commission_booking_token') is not _BOOKING_TOKEN:
            raise AccessError(_('Commission journal links are managed by the accrual process.'))
        return super().create(vals_list)

    def write(self, vals):
        internal = self.env.context.get('commission_booking_token') is _BOOKING_TOKEN
        if _MOVE_LINK_FIELDS & vals.keys() and not internal:
            raise AccessError(_('Commission journal links are managed by the accrual process.'))
        if not internal and {'state', 'line_ids', 'journal_id', 'date', 'company_id', 'currency_id', 'partner_id'} & vals.keys() and self._is_commission_generated():
            raise UserError(_('Generated commission journal entries are managed by the commission booking process.'))
        return super().write(vals)

    def _commission_reverse_accruals(self):
        for move in self.sudo().filtered(lambda m: m.state == 'posted' and not m.commission_is_reversal and not m.commission_reversed_by_id):
            internal = move.with_context(commission_booking_token=_BOOKING_TOKEN)
            reversal = internal._reverse_moves([{
                'date': fields.Date.context_today(move), 'ref': _('Reversal of commission accrual: %s') % move.name,
                'commission_source_invoice_id': move.commission_source_invoice_id.id, 'commission_is_reversal': True,
                'commission_debit_snapshot_id': move.commission_debit_snapshot_id.id, 'commission_credit_snapshot_id': move.commission_credit_snapshot_id.id,
            }])
            reversal.action_post()
            internal.commission_reversed_by_id = reversal.id

    def _reverse_moves(self, default_values_list=None, cancel=False):
        if self._is_commission_generated() and self.env.context.get('commission_booking_token') is not _BOOKING_TOKEN:
            raise UserError(_('Reverse commission accruals through the original commission source.'))
        return super()._reverse_moves(default_values_list, cancel)

    def _commission_before_reset(self):
        if self._is_commission_generated():
            raise UserError(_('Generated commission entries cannot be reset or cancelled manually.'))
        invoices = self.filtered(lambda move: move.move_type in ('out_invoice', 'out_refund'))
        if invoices:
            self.env.cr.execute(
                'SELECT id FROM account_move WHERE id IN %s ORDER BY id FOR UPDATE', [tuple(invoices.ids)],
            )
        entries = self.env['sales.commission.entry'].sudo().search([('move_id', 'in', invoices.ids)])
        if entries.filtered('commission_booking_month'):
            raise UserError(_('This invoice is included in a closed commission month. Use a credit note to adjust it.'))
        return entries.accrual_move_id

    def button_draft(self):
        accruals = self._commission_before_reset()
        result = super().button_draft()
        accruals._commission_reverse_accruals()
        return result

    def button_cancel(self):
        accruals = self._commission_before_reset()
        result = super().button_cancel()
        accruals._commission_reverse_accruals()
        return result

    def unlink(self):
        if self._is_commission_generated():
            raise UserError(_('Commission journal entries must remain in the audit trail.'))
        return super().unlink()


class MoveLine(models.Model):
    _inherit = 'account.move.line'

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get('commission_booking_token') is not _BOOKING_TOKEN:
            default_move = self.env.context.get('default_move_id')
            move_ids = [v.get('move_id', default_move) for v in vals_list if v.get('move_id', default_move)]
            if self.env['account.move'].sudo().browse(move_ids)._is_commission_generated():
                raise UserError(_('Generated commission lines are read-only.'))
        lines = super().create(vals_list)
        if self.env.context.get('commission_booking_token') is not _BOOKING_TOKEN and lines.move_id.sudo()._is_commission_generated():
            raise UserError(_('Generated commission lines are read-only.'))
        return lines

    def write(self, vals):
        protected = {'balance', 'debit', 'credit', 'account_id', 'amount_currency', 'currency_id', 'move_id', 'partner_id', 'tax_ids', 'analytic_distribution', 'quantity', 'price_unit', 'discount', 'name'}
        moves = self.move_id | self.env['account.move'].browse(vals.get('move_id'))
        if self.env.context.get('commission_booking_token') is not _BOOKING_TOKEN and protected & vals.keys() and moves.sudo()._is_commission_generated():
            raise UserError(_('Generated commission lines are read-only.'))
        return super().write(vals)

    def unlink(self):
        if self.env.context.get('commission_booking_token') is not _BOOKING_TOKEN and self.move_id.sudo()._is_commission_generated():
            raise UserError(_('Generated commission lines must remain in the audit trail.'))
        return super().unlink()
