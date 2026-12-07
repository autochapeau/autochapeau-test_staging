from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from .test_accounting import TestCommissionAccrual


class TestLedgerReview(TestCommissionAccrual):
    def configure_agency_accruals(self):
        company = self.env.company
        debit, credit = self.env['account.account'].create([
            {'name': 'Agency expense', 'code': 'CSAGE', 'account_type': 'expense', 'company_id': company.id},
            {'name': 'Agency payable', 'code': 'CSAGP', 'account_type': 'liability_current', 'company_id': company.id},
        ])
        journal = self.env['account.journal'].create({
            'name': 'Agency commission', 'code': 'CSAG', 'type': 'general', 'company_id': company.id,
        })
        company.write({
            'agency_commission_accrual_enabled': True, 'agency_commission_journal_id': journal.id,
            'agency_commission_debit_account_id': debit.id, 'agency_commission_credit_account_id': credit.id,
        })
        return journal, debit, credit

    def external_invoice(self, price=1000, agency=200):
        invoice = self.invoice(price=price)
        order = invoice.invoice_line_ids.sale_line_ids.order_id
        partner = self.env['res.partner'].create({'name': 'QA agency contact', 'parent_id': self.partner_a.id})
        values = {'order_type': 'extern', 'agency_id': self.partner_a.id, 'agency_salesperson_id': partner.id}
        if 'commission_autochapeau_amount' in order._fields:
            values['commission_autochapeau_amount'] = agency
        else:
            values['commission_amount'] = agency
        order.write(values)
        # Changing Intern to Extern intentionally clears order lines in partner_management.
        # Supply the final Extern lines and invoice attribution after that transition.
        order.order_line.unlink()
        sol = self.env['sale.order.line'].create({'order_id': order.id, 'product_id': self.product.id,
            'product_uom_qty': 1, 'price_unit': price, 'tax_id': [Command.clear()]})
        invoice.invoice_line_ids.sale_line_ids = [Command.set(sol.ids)]
        self.assertEqual(order._commission_agency_amount(), agency)
        return invoice, order, partner

    def test_video_order_leader_discount_and_excluded_sales_snapshot(self):
        self.branch.user_id = self.manager
        self.alice.commission_sales_ineligible = True
        invoice = self.invoice(price=1000, discount=10)
        invoice.action_post()
        entry = self.entries(invoice)
        self.assertEqual(entry.sale_order_ids, invoice.invoice_line_ids.sale_line_ids.order_id)
        self.assertEqual(entry.team_leader_id, self.manager)
        self.assertEqual(entry.discount_percent, 10)
        self.assertTrue(entry.sales_ineligible)
        self.assertEqual(entry.base, 900)
        self.assertEqual(entry.amount, 0)
        self.assertEqual(entry.status, 'earned')
        self.assertIn('checkbox', entry.note)
        self.assertFalse(entry.accrual_move_id)
        self.alice.commission_sales_ineligible = False
        self.assertTrue(entry.sales_ineligible)
        self.assertEqual(entry.amount, 0)

    def test_video_agency_deducts_base_and_books_separate_monthly_settings(self):
        journal, debit, credit = self.configure_agency_accruals()
        centre, other_centre = self.analytic_accounts()
        invoice, order, partner = self.external_invoice()
        order.analytic_account_id = centre
        invoice.invoice_line_ids.analytic_distribution = {str(other_centre.id): 100}
        self.assertFalse(self.entries(invoice))
        invoice.action_post()
        sale = self.entries(invoice).filtered(lambda e: e.entry_kind == 'sale')
        agency = self.entries(invoice).filtered(lambda e: e.entry_kind == 'agency')
        self.assertEqual(sale.gross_base, 1000)
        self.assertEqual(sale.agency_deduction, 200)
        self.assertEqual(sale.base, 800)
        self.assertEqual(sale.amount, 80)
        self.assertEqual(agency.amount, 200)
        self.assertEqual(agency.agency_partner_id, partner)
        self.assertEqual(agency.base, 0)  # Do not double count invoice revenue.
        self.assertFalse(agency.accrual_move_id | sale.accrual_move_id)
        self.book_month()
        self.assertEqual(sale.accrual_move_id.journal_id, self.accrual_journal)
        self.assertEqual(agency.accrual_move_id.state, 'posted')
        self.assertEqual(agency.accrual_move_id.journal_id, journal)
        expense, liability = (
            agency.accrual_move_id.line_ids.filtered(lambda line: line.account_id == account)
            for account in (debit, credit)
        )
        self.assertEqual(expense.debit, 200)
        self.assertEqual(expense.analytic_distribution, {str(centre.id): 100})
        self.assertEqual(liability.credit, 200)
        self.assertEqual(agency.accrual_move_id.partner_id, partner)
        self.assertEqual(agency.accrual_move_id.line_ids.partner_id, partner)
        invoice._snapshot_commissions()
        self.assertEqual(len(self.entries(invoice)), 2)

    def test_agency_uses_order_line_distribution_when_order_account_is_empty(self):
        self.configure_agency_accruals()
        centre_a, centre_b = self.analytic_accounts()
        invoice, order, partner = self.external_invoice()
        order.analytic_account_id = False
        order.order_line.analytic_distribution = {str(centre_a.id): 60, str(centre_b.id): 40}
        invoice.invoice_line_ids.analytic_distribution = {str(centre_a.id): 100}
        invoice.action_post()
        self.book_month(kind='agency')
        agency = self.entries(invoice).filtered(lambda entry: entry.entry_kind == 'agency')
        lines = agency.accrual_move_id.line_ids.filtered('debit')
        self.assertEqual({next(iter(line.analytic_distribution)): line.debit for line in lines},
                         {str(centre_a.id): 120, str(centre_b.id): 80})
        self.assertEqual(agency.accrual_move_id.line_ids.partner_id, partner)

    def test_agency_settings_require_separate_accounts_and_journal(self):
        company = self.env.company
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            company.write({
                'agency_commission_accrual_enabled': True,
                'agency_commission_journal_id': self.accrual_journal.id,
                'agency_commission_debit_account_id': self.expense.id,
                'agency_commission_credit_account_id': self.payable.id,
            })

    def test_video_partial_agency_refund_preserves_original_fixed_amount(self):
        self.configure_agency_accruals()
        invoice, order, partner = self.external_invoice()
        invoice.action_post()
        if 'commission_autochapeau_amount' in order._fields:
            order.commission_autochapeau_amount = 0
        else:
            order.commission_amount = 0
        refund = invoice._reverse_moves([{'date': '2026-11-03', 'invoice_date': '2026-11-03'}])
        refund.invoice_line_ids.quantity = .25
        refund.action_post()
        sale = self.entries(refund).filtered(lambda e: e.entry_kind == 'sale')
        agency = self.entries(refund).filtered(lambda e: e.entry_kind == 'agency')
        self.assertEqual(sale.agency_deduction, -50)
        self.assertEqual(sale.base, -200)
        self.assertEqual(sale.amount, -20)
        self.assertEqual(agency.amount, -50)
        self.assertEqual(agency.agency_partner_id, partner)
        self.book_month()
        self.assertEqual(agency.accrual_move_id.state, 'posted')
        self.assertEqual(agency.accrual_move_id, self.entries(invoice).filtered(lambda e: e.entry_kind == 'agency').accrual_move_id)

    def test_video_partial_invoices_allocate_fixed_agency_once(self):
        invoice, order, partner = self.external_invoice()
        invoice.invoice_line_ids.quantity = .4
        invoice.action_post()
        self.assertEqual(self.entries(invoice).filtered(lambda e: e.entry_kind == 'agency').amount, 80)
        next_invoice = invoice.copy({'invoice_date': '2026-11-03'})
        next_invoice.invoice_line_ids.quantity = .6
        next_invoice.invoice_line_ids.sale_line_ids = [Command.set(invoice.invoice_line_ids.sale_line_ids.ids)]
        next_invoice.action_post()
        self.assertEqual(self.entries(next_invoice).filtered(lambda e: e.entry_kind == 'agency').amount, 120)

    def test_video_agency_multiline_rounding_keeps_the_exact_fixed_amount(self):
        invoice, order, partner = self.external_invoice(agency=500)
        line = invoice.invoice_line_ids
        line.price_unit = 333.33
        for price in (333.33, 333.34):
            line.copy({'move_id': invoice.id, 'price_unit': price,
                'sale_line_ids': [Command.set(line.sale_line_ids.ids)]})
        invoice.action_post()
        entries = self.entries(invoice)
        self.assertEqual(self.env.company.currency_id.compare_amounts(
            sum(entries.filtered(lambda e: e.entry_kind == 'sale').mapped('agency_deduction')), 500), 0)
        self.assertEqual(entries.filtered(lambda e: e.entry_kind == 'agency').amount, 500)

    def test_video_bulk_booking_checks_finance_scope_and_is_idempotent(self):
        self.env.company.commission_accrual_enabled = False
        first = self.invoice(price=1000)
        second = self.invoice(price=500)
        (first | second).action_post()
        entries = self.entries(first) | self.entries(second)
        self.env.company.commission_accrual_enabled = True
        with self.assertRaises(AccessError):
            entries.with_user(self.alice).action_book_selected()
        self.admin.groups_id |= self.env.ref('account.group_account_manager')
        action = entries.with_user(self.admin).action_book_selected()
        self.assertEqual(action['res_model'], 'sales.commission.monthly.booking')
        self.book_month()
        moves = entries.accrual_move_id
        self.assertEqual(len(moves), 1)
        self.book_month()
        self.assertEqual(entries.accrual_move_id, moves)

    def test_invoice_discount_policy_boundaries_and_breakdown(self):
        self.rule.action_add_standard_discount_bands()
        self.rule.action_add_standard_discount_bands()
        self.assertEqual(self.rule.discount_band_ids.mapped('payable_percent'), [120, 100, 75])
        for discount, adjustment in ((0, 20), (0.01, 0), (10, 0), (10.01, -25), (20, -25), (20.01, 0)):
            with self.subTest(discount=discount):
                invoice = self.invoice(price=10000, discount=discount)
                invoice.action_post()
                entry = self.entries(invoice)
                amount = entry.currency_id.round(invoice.amount_untaxed * .1)
                delta = entry.currency_id.round(amount * adjustment / 100)
                self.assertTrue(entry.commission_invoice_discount_used)
                self.assertEqual(entry.commission_invoice_discount, discount)
                self.assertEqual(entry.commission_adjustment_percent, adjustment)
                self.assertEqual(entry.commission_base_amount, amount)
                self.assertEqual(entry.commission_discount_amount, delta)
                self.assertEqual(entry.amount, entry.currency_id.round(amount + delta))

    def test_invoice_discount_is_weighted_and_uses_each_category_policy(self):
        self.rule.action_add_standard_discount_bands()
        service_rule = self.env['sales.commission.rule'].search([
            ('company_id', '=', self.env.company.id), ('service_category_id', '=', self.service_category.id),
        ])
        service_rule.action_add_standard_discount_bands()
        service_rule.discount_band_ids.filtered(lambda band: band.discount_from == 0.01).adjustment_percent = -10
        invoice = self.invoice(price=900)
        service_order = invoice.invoice_line_ids.sale_line_ids.order_id
        sol = self.env['sale.order.line'].create({
            'order_id': service_order.id, 'product_id': self.service.id, 'product_uom_qty': 1, 'price_unit': 100,
        })
        invoice.invoice_line_ids.copy({
            'move_id': invoice.id, 'product_id': self.service.id, 'price_unit': 100, 'discount': 20,
            'sale_line_ids': [Command.set(sol.ids)],
        })
        invoice.action_post()
        entries = self.entries(invoice)
        self.assertEqual(set(entries.mapped('commission_invoice_discount')), {2})
        product = entries.filtered(lambda entry: entry.product_id == self.product)
        service = entries.filtered(lambda entry: entry.product_id == self.service)
        self.assertEqual(product.commission_adjustment_percent, 0)
        self.assertEqual(product.amount, 90)
        self.assertEqual(service.commission_adjustment_percent, -10)
        self.assertAlmostEqual(service.commission_base_amount, 5.60, places=2)
        self.assertAlmostEqual(service.amount, 5.04, places=2)

    def test_fixed_invoice_discount_selects_band_and_monthly_booking_uses_net_commission(self):
        self.rule.action_add_standard_discount_bands()
        discount_product = self.env['product.product'].create({
            'name': 'Invoice discount fixture', 'taxes_id': [Command.clear()],
        })
        self.env.company.sale_discount_product_id = discount_product
        invoice = self.invoice(price=1000)
        invoice.invoice_line_ids.copy({
            'move_id': invoice.id, 'product_id': discount_product.id, 'price_unit': -150,
            'sale_line_ids': [Command.clear()],
        })
        invoice.action_post()
        entry = self.entries(invoice).filtered(lambda item: item.product_id == self.product)
        self.assertEqual(entry.commission_invoice_discount, 15)
        self.assertEqual(entry.commission_discount_amount, -25)
        self.assertEqual(entry.amount, 75)
        self.book_month()
        self.assertEqual(entry.accrual_move_id.line_ids.filtered(lambda item: item.account_id == self.expense).debit, 75)

    def test_refund_preserves_original_invoice_discount_policy_after_rule_change(self):
        self.rule.action_add_standard_discount_bands()
        invoice = self.invoice(price=1000, discount=15)
        invoice.action_post()
        self.rule.discount_band_ids.filtered(lambda band: band.discount_from == 10.01).adjustment_percent = -50
        refund = invoice._reverse_moves([{'date': '2026-11-03', 'invoice_date': '2026-11-03'}])
        refund.invoice_line_ids.quantity = .25
        refund.action_post()
        entry = self.entries(refund)
        self.assertEqual(entry.commission_invoice_discount, 15)
        self.assertEqual(entry.commission_adjustment_percent, -25)
        self.assertAlmostEqual(entry.commission_base_amount, -21.25, places=2)
        self.assertAlmostEqual(entry.commission_discount_amount, 5.31, places=2)
        self.assertAlmostEqual(entry.amount, -15.94, places=2)

    def test_discount_policy_rejects_overlapping_category_ranges(self):
        self.rule.action_add_standard_discount_bands()
        band = self.rule.discount_band_ids.filtered(lambda item: item.discount_from == 10.01)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            band.discount_from = 10

    def test_video_dashboard_own_rules_estimate_and_eligibility_access(self):
        data = self.env['sales.commission.entry'].with_user(self.alice).dashboard('2026-11-01')
        self.assertIn(self.rule.id, [r['id'] for r in data['own_rules']])
        bob_rules = self.env['sales.commission.rule'].search([('user_ids', 'in', self.bob.id)])
        self.assertFalse(set(bob_rules.ids) & {r['id'] for r in data['own_rules']})
        self.assertIn('Finance', data['estimated_message'])
        with self.assertRaises(AccessError):
            self.alice.with_user(self.alice).write({'commission_sales_ineligible': True})

    def test_video_finance_can_retry_unbooked_but_never_reprice_booked_commissions(self):
        self.env.company.commission_accrual_enabled = False
        invoice = self.invoice(price=1000)
        invoice.action_post()
        self.alice.commission_sales_ineligible = True
        self.admin.groups_id |= self.env.ref('account.group_account_manager')
        self.entries(invoice).with_user(self.admin).action_recalculate_unbooked()
        self.assertEqual(self.entries(invoice).amount, 0)
        self.assertTrue(self.entries(invoice).sales_ineligible)
        self.alice.commission_sales_ineligible = False
        self.env.company.commission_accrual_enabled = True
        booked = self.invoice(price=1000)
        booked.action_post()
        self.book_month()
        with self.assertRaises(UserError):
            self.entries(booked).with_user(self.admin).action_recalculate_unbooked()

    def management_rule(self):
        self.branch.user_id = self.manager
        self.env['sales.commission.target'].create({'team_id': self.branch.id, 'month': '2026-11-01', 'amount': 1000})
        return self.env['sales.commission.rule'].create({
            'name': 'Monthly team target commission', 'user_ids': [Command.set(self.manager.ids)],
            'commission_basis': 'monthly_target', 'calculation_method': 'tiers',
            'date_from': '2026-11-01', 'date_to': '2026-11-30',
            'management_tier_ids': [Command.create({'achievement_from': 85, 'achievement_to': 99.99, 'rate': 1}),
                Command.create({'achievement_from': 100, 'achievement_to': 0, 'rate': 2})],
        })

    def test_video_management_one_closed_month_target_value_not_sales_base(self):
        rule = self.management_rule()
        invoice = self.invoice(price=1500)
        invoice.action_post()
        Ledger = self.env['sales.commission.entry']
        Ledger._calculate_management_periods(self.env.company, '2026-11-01', '2026-11-30')
        entry = Ledger.search([('rule_id', '=', rule.id), ('entry_kind', '=', 'manager')])
        self.assertEqual(len(entry), 1)
        self.assertEqual(entry.management_target_amount, 1000)
        self.assertEqual(entry.management_sales_amount, 1500)
        self.assertEqual(entry.achievement_percent, 150)
        self.assertEqual(entry.amount, 20)  # 2% of TARGET 1000, not sales 1500.
        self.assertEqual(entry.base, 0)
        Ledger._calculate_management_periods(self.env.company, '2026-11-01', '2026-11-30')
        self.assertEqual(Ledger.search_count([('rule_id', '=', rule.id)]), 1)
        self.assertFalse(entry.accrual_move_id)
        self.admin.groups_id |= self.env.ref('account.group_account_manager')
        entry.with_user(self.admin).action_accrue()
        self.assertEqual(entry.accrual_move_id.state, 'posted')
        self.assertEqual(entry.accrual_move_id.line_ids.filtered(lambda l: l.account_id == self.expense).debit, 20)
        with self.assertRaises(UserError):
            entry.accrual_move_id.button_draft()

    def test_video_management_no_invoices_below_threshold_and_current_month(self):
        rule = self.management_rule()
        Ledger = self.env['sales.commission.entry']
        Ledger._calculate_management_periods(self.env.company, '2026-11-01', '2026-11-30')
        entry = Ledger.search([('rule_id', '=', rule.id)])
        self.assertEqual(entry.amount, 0)
        self.assertEqual(entry.achievement_percent, 0)
        today = fields.Date.context_today(Ledger)
        Ledger._calculate_management_periods(self.env.company, today.replace(day=1), today)
        self.assertFalse(Ledger.search([('management_month', '=', today.replace(day=1))]))

    def test_video_management_counts_parent_target_once_and_keeps_personal_exclusion_separate(self):
        rule = self.management_rule()
        self.region.user_id = self.manager
        self.env['sales.commission.target'].create({'team_id': self.region.id, 'month': '2026-11-01', 'amount': 2000})
        self.manager.commission_sales_ineligible = True
        self.invoice(price=2000).action_post()
        Ledger = self.env['sales.commission.entry']
        Ledger._calculate_management_periods(self.env.company, '2026-11-01', '2026-11-30')
        entry = Ledger.search([('rule_id', '=', rule.id)])
        self.assertEqual(entry.management_target_amount, 2000)
        self.assertEqual(entry.amount, 40)
        self.assertFalse(entry.sales_ineligible)
