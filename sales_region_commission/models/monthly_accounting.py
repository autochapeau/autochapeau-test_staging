from collections import defaultdict

from dateutil.relativedelta import relativedelta

from odoo import _, api, Command, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare

from .accounting import _BOOKING_TOKEN


class MonthlyCommissionBooking(models.TransientModel):
    _name = 'sales.commission.monthly.booking'
    _description = 'Book monthly commission accruals'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    month = fields.Date(
        required=True,
        default=lambda self: fields.Date.context_today(self).replace(day=1) - relativedelta(months=1),
        help='Any date in the commission month. The journal entry uses the last day of that month.',
    )
    kind = fields.Selection(
        [('sale', 'Salesperson'), ('agency', 'Agency'), ('both', 'All enabled commission types')],
        required=True, default='both',
    )
    include_earlier = fields.Boolean(
        string='Include earlier unbooked commissions',
        help='Include earlier ledger entries in this month, for example invoices backdated after an earlier close.',
    )

    def action_book(self):
        self.ensure_one()
        Ledger = self.env['sales.commission.entry']
        Ledger._check_commission_booking_access()
        if self.company_id not in self.env.companies:
            raise AccessError(_('Select a company you can access.'))

        month = self.month.replace(day=1)
        month_end = month + relativedelta(months=1, days=-1)
        if month_end >= fields.Date.context_today(self):
            raise UserError(_('Select a completed calendar month.'))

        company = self.company_id.sudo()
        kinds = ('sale', 'agency') if self.kind == 'both' else (self.kind,)
        settings = {}
        for kind in kinds:
            enabled, journal, debit, credit = company._commission_accounting_settings(kind)
            if enabled:
                company._validate_commission_accounts(journal, debit, credit)
                settings[kind] = (journal, debit, credit)
        if not settings:
            raise UserError(_('Enable the selected commission type in Accounting settings first.'))

        Move = self.env['account.move'].sudo().with_company(company).with_context(
            commission_booking_token=_BOOKING_TOKEN,
        )
        domain = [('company_id', '=', company.id), ('commission_month', '=', month),
                  ('commission_month_kind', 'in', list(settings))]
        existing = Move.search(domain)
        if 'sale' in settings:
            Ledger._sync_fixed_month(company, month, month_end)

        kinds_to_book = list(settings) + (['fixed'] if 'sale' in settings else [])
        entries = Ledger.sudo().search([
            ('company_id', '=', company.id), ('entry_kind', 'in', kinds_to_book),
            ('status', '=', 'earned'), ('amount', '!=', 0),
            ('accrual_move_id', '=', False), ('commission_booking_month', '=', False),
            '|', '&', ('entry_kind', '=', 'fixed'), ('fixed_month', '=', month),
                 '&', ('move_id.state', '=', 'posted'), ('date', '<=', month_end),
        ] + ([] if self.include_earlier else [('date', '>=', month)]))
        if entries:
            invoices = entries.move_id
            if invoices:
                # Lock source invoices in the same order used by invoice reset.
                self.env.cr.execute(
                    'SELECT id FROM account_move WHERE id IN %s ORDER BY id FOR UPDATE',
                    [tuple(invoices.ids)],
                )
            entries.invalidate_recordset(['accrual_move_id', 'commission_booking_month'])
            entries = entries.exists().filtered(
                lambda entry: not entry.accrual_move_id and not entry.commission_booking_month
                and (entry.entry_kind == 'fixed' or entry.move_id.state == 'posted')
                and not entry.currency_id.is_zero(entry.amount)
            )
            existing |= self._book_entries(Move, company, entries, settings, existing, month, month_end)

        action = self.env['ir.actions.actions']._for_xml_id('account.action_move_journal_line')
        action.update(name=_('Monthly commission journal entries'), domain=[('id', 'in', existing.ids)])
        return action

    def _book_entries(self, Move, company, entries, settings, existing, month, month_end):
        groups = defaultdict(lambda: entries.browse())
        closed = {(move.commission_month_kind, move.commission_month_partner_id.id) for move in existing}
        new_moves = Move.browse()
        for entry in entries:
            partner = entry._commission_partner()
            if not partner:
                raise UserError(_('Set a commission beneficiary on %s before booking.') % entry.move_id.display_name)
            entry_kind = 'sale' if entry.entry_kind == 'fixed' else entry.entry_kind
            key = (entry_kind, partner.id)
            if key in closed and entry.entry_kind == 'fixed':
                raise UserError(_(
                    '%(person)s already has a posted entry for %(month)s. The fixed commission was not included in that entry.',
                    person=partner.display_name, month=month.strftime('%Y-%m'),
                ))
            if key in closed:
                raise UserError(_(
                    '%(person)s already has a journal entry for this commission type and month. '
                    'Book late amounts in a later month using Include earlier unbooked commissions.',
                    person=partner.display_name,
                ))
            groups[key] |= entry

        if groups and month_end <= self.company_id._get_user_fiscal_lock_date():
            raise UserError(_('The selected month is locked. Book the pending amounts in an open month.'))

        for (kind, partner_id), group in groups.items():
            journal, debit, credit = settings[kind]
            partner = self.env['res.partner'].sudo().browse(partner_id)
            label = _('%(type)s commission / %(person)s / %(month)s',
                      type=_('Agency') if kind == 'agency' else _('Salesperson'),
                      person=partner.display_name, month=month.strftime('%Y-%m'))
            expense_amounts = defaultdict(float)
            payable_amounts = defaultdict(float)
            for entry in group:
                expense, payable = debit, credit
                if entry.move_id.move_type == 'out_refund':
                    origin = entry.origin_id
                    if not (origin.accrual_move_id or origin.commission_booking_month or origin in entries):
                        raise UserError(_('Book the original commission before the credit note %s.') % entry.move_id.display_name)
                    if origin.commission_booking_month:
                        # A monthly move can include adjustments to several historical account pairs.
                        expense = origin.commission_expense_account_id
                        payable = origin.commission_payable_account_id
                    elif origin.accrual_move_id:
                        expense = origin.accrual_move_id.commission_debit_snapshot_id
                        payable = origin.accrual_move_id.commission_credit_snapshot_id
                analytics = entry._monthly_commission_amounts()
                for distribution, amount in analytics:
                    expense_amounts[(expense, tuple(sorted(distribution.items())), entry.entry_kind == 'fixed')] += amount
                payable_amounts[payable] -= entry.amount
                entry.write({
                    'commission_booked_analytics': analytics,
                    'commission_expense_account_id': expense.id,
                    'commission_payable_account_id': payable.id,
                })

            commands = []
            for (account, distribution, fixed), amount in expense_amounts.items():
                line_label = _('Fixed monthly commission') if fixed else label
                values = self._commission_line(account, amount, partner, line_label, month_end, dict(distribution))
                if values:
                    commands.append(Command.create(values))
            for account, amount in payable_amounts.items():
                values = self._commission_line(account, amount, partner, label, month_end)
                if values:
                    commands.append(Command.create(values))
            move = Move.browse()
            if commands:
                move = Move.create({
                    'move_type': 'entry', 'company_id': company.id, 'journal_id': journal.id,
                    'date': month_end, 'ref': label, 'partner_id': partner.id, 'commission_month': month,
                    'commission_month_kind': kind, 'commission_month_partner_id': partner.id,
                    'line_ids': commands,
                })
                move.action_post()
                new_moves |= move
            group.write({'accrual_move_id': move.id, 'commission_booking_month': month})
        return new_moves

    def _commission_line(self, account, amount, partner, label, date, distribution=None):
        balance = account.company_id.currency_id.round(amount)
        if not balance:
            return False
        return {
            'name': label, 'account_id': account.id, 'partner_id': partner.id,
            'debit': max(balance, 0), 'credit': max(-balance, 0), 'tax_ids': [Command.clear()],
            'date_maturity': date if account.account_type == 'liability_payable' else False,
            'analytic_distribution': distribution or False,
        }


class Entry(models.Model):
    _inherit = 'sales.commission.entry'

    commission_expense_account_id = fields.Many2one('account.account', readonly=True, copy=False, ondelete='restrict')
    commission_payable_account_id = fields.Many2one('account.account', readonly=True, copy=False, ondelete='restrict')

    def _monthly_commission_amounts(self):
        self.ensure_one()
        if self.entry_kind == 'fixed':
            account = self.fixed_analytic_account_id
            return [({str(account.id): 100} if account else {}, self.amount)]
        if self.entry_kind == 'sale':
            original = self.origin_id.commission_booked_analytics
            if original:
                weights = [(distribution, abs(amount)) for distribution, amount in original]
            else:
                weights = [(self._commission_line_distribution(), 1)]
        else:
            order = self.source_order_id
            account = order.analytic_account_id
            original = self.origin_id.commission_booked_analytics
            if self.commission_agency_analytics:
                weights = [(self.commission_agency_analytics, 1)]
            elif original and len(original) == 1:
                weights = [(original[0][0], 1)]
            elif account and not self.origin_id:
                weights = [({str(account.id): 100}, 1)]
            else:
                lines = self.move_id.commission_entry_ids.filtered(
                    lambda entry: entry.entry_kind == 'sale' and entry.sale_order_ids == order
                    and entry.agency_deduction
                )
                weights = [
                    (entry.commission_agency_analytics or entry._commission_line_distribution(prefer_order=True),
                     abs(entry.agency_deduction))
                    for entry in lines
                ]
            weights = weights or [({}, 1)]

        total = sum(weight for distribution, weight in weights)
        allocated = 0
        cumulative_weight = 0
        amounts = []
        for distribution, weight in weights:
            cumulative_weight += weight
            subtotal = self.currency_id.round(self.amount * cumulative_weight / total)
            amounts.extend(self._split_commission_distribution(distribution, subtotal - allocated))
            allocated = subtotal
        return amounts

    def _commission_line_distribution(self, prefer_order=False):
        self.ensure_one()
        line = self.invoice_line_id
        if self.origin_id.invoice_line_id:
            line = self.origin_id.invoice_line_id
        sale_lines = line.sale_line_ids
        order_distribution = sale_lines.analytic_distribution if len(sale_lines) == 1 else {}
        if prefer_order and order_distribution and not self.origin_id:
            return order_distribution
        if line.analytic_distribution or order_distribution:
            return line.analytic_distribution or order_distribution
        accounts = sale_lines.order_id.analytic_account_id
        return {str(accounts.id): 100} if len(accounts) == 1 else {}

    def _split_commission_distribution(self, distribution, amount):
        percentage = sum(distribution.values())
        precision = self.env['decimal.precision'].precision_get('Percentage Analytic')
        if not distribution or any(value < 0 for value in distribution.values()) or float_compare(
            percentage, 100, precision_digits=precision,
        ) > 0:
            # Multiple independent analytic plans can each carry the full amount.
            return [(distribution, amount)]
        allocated = 0
        cumulative = 0
        amounts = []
        for accounts, share in sorted(distribution.items()):
            cumulative += share
            subtotal = self.currency_id.round(amount * min(cumulative, 100) / 100)
            if subtotal != allocated:
                amounts.append(({accounts: 100}, subtotal - allocated))
            allocated = subtotal
        if not self.currency_id.is_zero(amount - allocated):
            amounts.append(({}, amount - allocated))
        return amounts or [(distribution, amount)]


class Move(models.Model):
    _inherit = 'account.move'

    commission_monthly_move_ids = fields.Many2many(
        'account.move', compute='_compute_commission_monthly_moves', string='Monthly commission entries',
        groups='account.group_account_manager',
    )
    commission_month = fields.Date(readonly=True, copy=False, index=True)
    commission_month_partner_id = fields.Many2one('res.partner', readonly=True, copy=False, ondelete='restrict')
    commission_month_kind = fields.Selection(
        [('sale', 'Salesperson'), ('agency', 'Agency')], readonly=True, copy=False,
    )
    _sql_constraints = [
        ('commission_company_month_partner_kind_unique',
         'unique(company_id, commission_month, commission_month_partner_id, commission_month_kind)',
         'Only one monthly commission journal entry is allowed per company, beneficiary and commission type.'),
    ]

    @api.depends('commission_entry_ids.commission_booking_month', 'commission_entry_ids.accrual_move_id')
    def _compute_commission_monthly_moves(self):
        for move in self:
            move.commission_monthly_move_ids = move.sudo().commission_entry_ids.filtered(
                'commission_booking_month'
            ).accrual_move_id
