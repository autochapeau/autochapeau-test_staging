from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from . import test_commission as commission_tests


@tagged('post_install', '-at_install')
class TestCommissionAccrual(commission_tests.TestCommissionStudio):
    """Exercise accruals in a company with no other invoice history."""

    _isolate_commission_company = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company=cls.env.company
        cls.expense=cls.env['account.account'].create({'name':'Commission expense test','code':'CSACCEXP','account_type':'expense','company_id':company.id})
        cls.payable=cls.env['account.account'].create({'name':'Commission payable test','code':'CSACCPAY','account_type':'liability_current','company_id':company.id})
        cls.accrual_journal=cls.env['account.journal'].create({'name':'Commission accrual test','code':'CSAC','type':'general','company_id':company.id})
        company.write({'commission_journal_id':cls.accrual_journal.id,'commission_debit_account_id':cls.expense.id,'commission_credit_account_id':cls.payable.id,'commission_accrual_enabled':True})

    def book_month(self, month='2026-11-01', kind='both', include_earlier=False):
        self.admin.groups_id |= self.env.ref('account.group_account_manager')
        wizard = self.env['sales.commission.monthly.booking'].with_user(self.admin).create({
            'month': month, 'kind': kind, 'include_earlier': include_earlier,
        })
        return wizard.action_book()

    def analytic_accounts(self):
        plan = self.env['account.analytic.plan'].create({'name': 'Commission cost centres'})
        return self.env['account.analytic.account'].create([
            {'name': name, 'plan_id': plan.id, 'company_id': self.env.company.id}
            for name in ('Commission centre A', 'Commission centre B')
        ])

    def fixed_target(self, amount=125, start='2026-11-01', period_type='month', team=None):
        return self.env['sales.commission.target'].create({
            'team_id': (team or self.branch).id, 'month': start, 'period_type': period_type, 'amount': 1000,
            'member_target_ids': [Command.create({
                'user_id': self.alice.id, 'amount': 1000, 'fixed_monthly_commission': amount,
            })],
        })

    def fixed_entries(self):
        return self.env['sales.commission.entry'].search([
            ('company_id', '=', self.env.company.id), ('entry_kind', '=', 'fixed'),
        ])

    def test_calculate_then_book_fixed_commission_without_invoices(self):
        target = self.fixed_target()
        preview = self.env['sales.commission.calculate'].with_user(self.admin).create({
            'date_from': '2026-11-01', 'date_to': '2026-11-30',
        })
        preview.action_calculate()
        preview.action_calculate()
        fixed = self.fixed_entries()
        self.assertEqual(len(fixed), 1)
        self.assertEqual(fixed.fixed_target_id, target)
        self.assertEqual(fixed.user_id, self.alice)
        self.assertEqual(fixed.amount, 125)
        self.assertFalse(fixed.invoice_line_id)
        self.assertFalse(fixed.accrual_move_id)
        self.assertEqual(fixed.with_user(self.admin).accounting_status, 'pending')
        self.book_month()
        move = fixed.accrual_move_id
        self.assertEqual(move.state, 'posted')
        self.assertEqual(move.line_ids.partner_id, self.alice.partner_id)
        self.assertEqual(move.line_ids.filtered(lambda line: line.account_id == self.expense).debit, 125)
        self.assertEqual(move.line_ids.filtered(lambda line: line.account_id == self.payable).credit, 125)
        self.assertEqual(sum(move.line_ids.mapped('balance')), 0)
        target.member_target_ids.fixed_monthly_commission = 250
        preview.action_calculate()
        self.book_month()
        self.assertEqual(self.fixed_entries(), fixed)
        self.assertEqual(fixed.amount, 125)
        self.assertEqual(fixed.accrual_move_id, move)

    def test_fixed_and_sales_commission_share_move_but_have_separate_expense_lines(self):
        target = self.fixed_target(amount=50)
        centre = self.analytic_accounts()[:1]
        self.branch.sales_analytic_account_id = centre
        invoice = self.invoice(price=1000)
        invoice.invoice_line_ids.analytic_distribution = {str(centre.id): 100}
        invoice.action_post()
        self.book_month(kind='sale')
        fixed = self.fixed_entries()
        ordinary = self.entries(invoice)
        self.assertEqual(fixed.accrual_move_id, ordinary.accrual_move_id)
        move = fixed.accrual_move_id
        expenses = move.line_ids.filtered(lambda line: line.account_id == self.expense)
        self.assertEqual(sorted(expenses.mapped('debit')), [50, 100])
        fixed_line = expenses.filtered(lambda line: line.debit == 50)
        self.assertIn('Fixed monthly commission', fixed_line.name)
        self.assertEqual(fixed_line.analytic_distribution, {str(centre.id): 100})
        self.assertEqual(move.line_ids.filtered(lambda line: line.account_id == self.payable).credit, 150)
        self.assertEqual(target.effective_amount, 1000)

    def test_fixed_commission_repeats_monthly_and_survives_target_redistribution(self):
        target = self.fixed_target(start='2026-10-01', period_type='quarter')
        original_member = target.member_target_ids
        target.action_distribute_members()
        self.assertIn(original_member, target.member_target_ids)
        self.assertEqual(original_member.fixed_monthly_commission, 125)
        preview = self.env['sales.commission.calculate'].with_user(self.admin).create({
            'date_from': '2026-10-01', 'date_to': '2026-11-30',
        })
        preview.action_calculate()
        self.assertEqual(set(str(date) for date in self.fixed_entries().mapped('fixed_month')),
                         {'2026-10-01', '2026-11-01'})
        self.book_month('2026-11-01', include_earlier=True)
        october = self.fixed_entries().filtered(lambda entry: entry.fixed_month.month == 10)
        november = self.fixed_entries() - october
        self.assertFalse(october.accrual_move_id)
        self.assertEqual(november.accrual_move_id.state, 'posted')
        self.book_month('2026-10-01')
        self.assertEqual(october.accrual_move_id.state, 'posted')
        self.assertEqual(len(self.fixed_entries().accrual_move_id), 2)

    def test_duplicate_monthly_fixed_amounts_for_one_salesperson_are_rejected(self):
        self.fixed_target()
        second = self.env['crm.team'].create({
            'name': 'Additional commission team', 'company_id': self.env.company.id, 'user_id': self.alice.id,
        })
        self.fixed_target(amount=200, team=second)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.book_month()
        self.assertFalse(self.fixed_entries())

    def test_fixed_amount_cannot_create_second_entry_for_a_closed_month(self):
        invoice = self.invoice()
        invoice.action_post()
        self.book_month()
        move = self.entries(invoice).accrual_move_id
        self.fixed_target()
        with self.assertRaises(UserError), self.env.cr.savepoint():
            self.book_month()
        self.assertFalse(self.fixed_entries())
        self.assertEqual(self.entries(invoice).accrual_move_id, move)

    def test_balanced_expense_payable_and_idempotency(self):
        centre_a, centre_b = self.analytic_accounts()
        invoices = self.invoice(price=1000) | self.invoice(price=500) | self.invoice(price=400)
        for invoice, distribution in zip(invoices, [
            {str(centre_a.id): 100},
            {str(centre_a.id): 100},
            {str(centre_a.id): 25, str(centre_b.id): 75},
        ]):
            invoice.invoice_line_ids.analytic_distribution = distribution
        invoices.action_post()
        entries = self.entries(invoices[0]) | self.entries(invoices[1]) | self.entries(invoices[2])
        self.assertFalse(entries.accrual_move_id)
        self.book_month()
        move = entries.accrual_move_id
        self.assertEqual(len(move), 1)
        self.assertEqual(move.state, 'posted')
        self.assertEqual(str(move.date), '2026-11-30')
        self.assertEqual(move.line_ids.partner_id, self.alice.partner_id)
        expenses = move.line_ids.filtered(lambda line: line.account_id == self.expense)
        self.assertEqual({next(iter(line.analytic_distribution)): line.debit for line in expenses},
                         {str(centre_a.id): 160, str(centre_b.id): 30})
        self.assertEqual(move.line_ids.filtered(lambda line: line.account_id == self.payable).credit, 190)
        self.assertEqual(sum(move.line_ids.mapped('balance')), 0)
        self.assertEqual(invoices[0].commission_monthly_move_ids, move)
        result = self.book_month()
        self.assertEqual(result['domain'], [('id', 'in', move.ids)])
        self.assertEqual(entries.accrual_move_id, move)

    def test_late_invoice_keeps_one_entry_per_beneficiary_and_month(self):
        invoice = self.invoice(invoice_date='2026-10-02')
        invoice.action_post()
        self.book_month('2026-10-01')
        late = self.invoice(invoice_date='2026-10-15')
        late.action_post()
        with self.assertRaises(UserError), self.env.cr.savepoint():
            self.book_month('2026-10-01')
        self.book_month()
        self.assertFalse(self.entries(late).accrual_move_id)
        self.book_month(include_earlier=True)
        original = self.entries(invoice).accrual_move_id
        adjustment = self.entries(late).accrual_move_id
        self.assertNotEqual(original, adjustment)
        self.assertEqual(str(original.commission_month), '2026-10-01')
        self.assertEqual(str(adjustment.commission_month), '2026-11-01')

    def test_partial_refund_uses_original_accounts_after_config_change(self):
        centre_a, centre_b = self.analytic_accounts()
        invoice = self.invoice(price=1000, invoice_date='2026-10-02')
        invoice.invoice_line_ids.analytic_distribution = {str(centre_a.id): 100}
        invoice.action_post()
        self.book_month('2026-10-01')
        replacement = self.env['account.account'].create({
            'name': 'Replacement expense test', 'code': 'CSACCEX2',
            'account_type': 'expense', 'company_id': self.env.company.id,
        })
        self.env.company.commission_debit_account_id = replacement
        refund = invoice._reverse_moves([{'date': '2026-11-02', 'invoice_date': '2026-11-02'}])
        refund.invoice_line_ids.quantity = .25
        refund.invoice_line_ids.analytic_distribution = {str(centre_b.id): 100}
        refund.action_post()
        self.book_month()
        move = self.entries(refund).accrual_move_id
        self.assertEqual(move.state, 'posted')
        expense = move.line_ids.filtered(lambda line: line.account_id == self.expense)
        self.assertEqual(expense.credit, 25)
        self.assertEqual(expense.analytic_distribution, {str(centre_a.id): 100})
        self.assertEqual(move.line_ids.filtered(lambda line: line.account_id == self.payable).debit, 25)

    def test_full_refund_in_same_month_nets_without_journal_entry(self):
        invoice = self.invoice()
        invoice.action_post()
        refund = invoice._reverse_moves([{'date': '2026-11-03', 'invoice_date': '2026-11-03'}])
        refund.action_post()
        self.book_month()
        entries = self.entries(invoice) | self.entries(refund)
        self.assertFalse(entries.accrual_move_id)
        self.assertEqual(set(entries.mapped('accounting_status')), {'netted'})
        self.book_month()
        self.assertFalse(entries.accrual_move_id)

    def test_generated_journals_and_lines_cannot_be_forged_or_changed(self):
        invoice = self.invoice()
        invoice.action_post()
        self.book_month('2026-11-01')
        move = self.entries(invoice).accrual_move_id
        with self.assertRaises(UserError):
            move.button_draft()
        with self.assertRaises(UserError):
            move.line_ids[:1].write({'debit': 999})
        with self.assertRaises(UserError):
            move.line_ids[:1].write({'analytic_distribution': False})
        with self.assertRaises(AccessError):
            move.write({'commission_month': False})
        with self.assertRaises(UserError):
            move._reverse_moves()
        with self.assertRaises(UserError):
            move.unlink()
        with self.assertRaises(UserError), self.env.cr.savepoint():
            self.env['account.move.line'].with_context(default_move_id=move.id, check_move_validity=False).create([
                {'name': 'Forbidden debit', 'account_id': self.expense.id, 'debit': 10},
                {'name': 'Forbidden credit', 'account_id': self.payable.id, 'credit': 10},
            ])

    def test_invalid_accounting_configuration(self):
        with self.assertRaises(ValidationError),self.env.cr.savepoint():self.env.company.commission_credit_account_id=self.expense
        with self.assertRaises(ValidationError),self.env.cr.savepoint():self.env.company.commission_journal_id=self.company_data['default_journal_sale']
        with self.assertRaises(ValidationError),self.env.cr.savepoint():self.env.company.commission_debit_account_id=False
        with self.assertRaises(AccessError):self.env.company.with_user(self.alice).write({'commission_accrual_enabled':False})

    def test_settings_save_enables_and_configures_accruals_together(self):
        company = self.env.company
        settings = self.env['res.config.settings']
        values = {
            'commission_accrual_enabled': True,
            'commission_journal_id': self.accrual_journal.id,
            'commission_debit_account_id': self.expense.id,
            'commission_credit_account_id': self.payable.id,
        }
        company.write({name: False for name in values})
        settings.create({'company_id': company.id, **values}).execute()
        self.assertEqual(company.read(list(values), load=None)[0], {'id': company.id, **values})
        defaults = settings.with_context(default_company_id=company.id).default_get(list(values))
        self.assertEqual({name: defaults[name] for name in values}, values)

        invalid = settings.create({'company_id': company.id, 'commission_credit_account_id': False})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            invalid.execute()
        self.assertEqual(company.commission_credit_account_id, self.payable)

    def test_review_zero_and_disabled_do_not_book(self):
        self.rule.active=False
        invoice=self.invoice();invoice.action_post()
        self.assertFalse(self.entries(invoice).accrual_move_id)
        self.rule.active=True;self.rule.rate=0
        zero=self.invoice();zero.action_post()
        self.assertEqual(self.entries(zero).accounting_status,'zero')
        self.assertFalse(self.entries(zero).accrual_move_id)
        self.rule.rate=10;self.env.company.commission_accrual_enabled=False
        disabled=self.invoice();disabled.action_post()
        self.assertFalse(self.entries(disabled).accrual_move_id)
        with self.assertRaises(AccessError):self.entries(disabled).with_user(self.admin).action_accrue()

    def test_historical_calculation_does_not_silently_book(self):
        self.env.company.commission_accrual_enabled=False
        invoice=self.invoice();invoice.action_post()
        self.env.company.commission_accrual_enabled=True
        wizard=self.env['sales.commission.calculate'].with_user(self.admin).create({'date_from':'2026-11-02','date_to':'2026-11-02'})
        wizard.action_calculate()
        self.assertFalse(self.entries(invoice).accrual_move_id)
        self.admin.groups_id |= self.env.ref('account.group_account_manager')
        action = self.entries(invoice).with_user(self.admin).action_accrue()
        self.assertEqual(action['res_model'], 'sales.commission.monthly.booking')
        self.book_month()
        self.assertEqual(self.entries(invoice).accrual_move_id.state, 'posted')

    def test_refund_of_pre_feature_invoice_never_debits_unbooked_liability(self):
        self.env.company.commission_accrual_enabled=False
        invoice=self.invoice();invoice.action_post()
        self.env.company.commission_accrual_enabled=True
        refund=invoice._reverse_moves([{'date':'2026-11-02','invoice_date':'2026-11-02'}]);refund.action_post()
        self.assertFalse(self.entries(refund).accrual_move_id)

    def test_payable_account_supports_standard_reconciliation(self):
        self.payable.write({'account_type':'liability_payable','reconcile':True})
        invoice = self.invoice()
        invoice.action_post()
        self.book_month()
        payable_line=self.entries(invoice).accrual_move_id.line_ids.filtered(lambda l:l.account_id==self.payable)
        self.assertTrue(payable_line.date_maturity)
        payment=self.env['account.move'].create({'move_type':'entry','journal_id':self.accrual_journal.id,'line_ids':[
            Command.create({'name':'Local settlement test','account_id':self.payable.id,'partner_id':self.alice.partner_id.id,'date_maturity':invoice.date,'debit':10}),
            Command.create({'name':'Local settlement offset','account_id':self.expense.id,'credit':10}),
        ]})
        payment.action_post()
        (payable_line|payment.line_ids.filtered(lambda l:l.account_id==self.payable)).reconcile()
        self.assertTrue(payable_line.reconciled)

    def test_closed_month_invoice_cannot_reset_or_cancel(self):
        invoice = self.invoice()
        invoice.action_post()
        self.book_month()
        for change_state in (invoice.button_draft, invoice.button_cancel):
            with self.assertRaises(UserError), self.env.cr.savepoint():
                change_state()
        self.assertEqual(invoice.state, 'posted')
        self.assertEqual(self.entries(invoice).accrual_move_id.state, 'posted')

    def test_legacy_accrual_is_skipped_and_keeps_its_reversal_workflow(self):
        from odoo.addons.sales_region_commission.models.accounting import _BOOKING_TOKEN

        invoice = self.invoice()
        invoice.action_post()
        entry = self.entries(invoice)
        original = self.env['account.move'].with_context(commission_booking_token=_BOOKING_TOKEN).create({
            'move_type': 'entry', 'journal_id': self.accrual_journal.id, 'date': invoice.date,
            'commission_source_invoice_id': invoice.id, 'commission_debit_snapshot_id': self.expense.id,
            'commission_credit_snapshot_id': self.payable.id, 'line_ids': [
                Command.create({'name': 'Old commission expense', 'account_id': self.expense.id, 'debit': 10}),
                Command.create({'name': 'Old commission payable', 'account_id': self.payable.id, 'credit': 10}),
            ],
        })
        original.action_post()
        entry.accrual_move_id = original
        self.book_month()
        self.assertEqual(entry.accrual_move_id, original)
        invoice.button_draft()
        self.assertEqual(original.commission_reversed_by_id.state, 'posted')
        self.assertTrue(original.commission_reversed_by_id.commission_is_reversal)
