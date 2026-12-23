from odoo import _, api, fields, models
from odoo.tools import format_amount, format_date


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    service_commission_preview = fields.Text(
        string='Service commission', compute='_compute_commission_preview',
        groups='sales_region_commission.group_user',
        help='Estimate on untaxed services at the category rate for 100% achievement. Does not change earnings.',
    )
    monthly_commission_total = fields.Monetary(
        string='Total monthly commission', compute='_compute_commission_preview',
        currency_field='commission_currency_id', groups='sales_region_commission.group_user',
    )
    commission_currency_id = fields.Many2one('res.currency', related='company_id.currency_id')

    @api.model
    def _own_monthly_commission(self, company, today):
        # Access to invoices is not required for salespeople. Always aggregate
        # their own entries with the ledger's normal record rules.
        ledger = self.env['sales.commission.entry']
        domain = [
            ('company_id', '=', company.id), ('user_id', '=', self.env.uid),
            ('status', '=', 'earned'), ('date', '>=', today.replace(day=1)), ('date', '<=', today),
            '|', ('entry_kind', 'in', ['fixed', 'manager']),
            '&', ('entry_kind', '=', 'sale'), ('move_id.state', '=', 'posted'),
        ]
        ids = ledger.sudo()._search(domain)
        return ledger._read_group([('id', 'in', ids)], [], ['amount:sum'])[0][0] or 0.0

    def _service_preview(self, today):
        self.ensure_one()
        services = self.order_line.filtered(lambda l: not l.display_type and not l.is_downpayment
            and l.product_id.detailed_type == 'service' and l.product_id.commission_category_id)
        rows = []
        for category, lines in services.grouped(lambda l: l.product_id.commission_category_id).items():
            rule = self.env['sales.commission.rule']._matching_rules(
                self.user_id, self.team_id, self.company_id, today, 'service', category)
            rate = None
            if len(rule) == 1:
                if rule.calculation_method == 'tiers':
                    tier = rule.tier_ids.filtered(lambda t: t._category_key() == ('service', category.id)
                        and t.achievement_from <= 100 and (not t.achievement_to or t.achievement_to >= 100))
                    if len(tier) == 1:
                        rate = tier.rate
                else:
                    rate = rule.rate
            if rate is None:
                rows.append(_('%s — no matching rate', category.name))
            else:
                amount = sum(self.currency_id.round(l.price_subtotal * rate / 100) for l in lines)
                rows.append(f'{category.name} ({rate:g}%) — {format_amount(self.env, amount, self.currency_id)}')
        return '\n'.join(rows)

    @api.depends_context('uid', 'tz', 'lang')
    @api.depends('user_id', 'team_id', 'company_id', 'currency_id', 'state',
                 'order_line.price_subtotal', 'order_line.product_id.commission_category_id',
                 'order_line.display_type', 'order_line.is_downpayment')
    def _compute_commission_preview(self):
        today = fields.Date.context_today(self)
        totals = {}
        for order in self:
            order.service_commission_preview = False
            order.monthly_commission_total = 0
            if (order.user_id != self.env.user or order.company_id not in self.env.companies
                    or order.state == 'cancel'):
                continue
            if order.company_id not in totals:
                totals[order.company_id] = self._own_monthly_commission(order.company_id, today)
            order.monthly_commission_total = totals[order.company_id]
            order.service_commission_preview = order._service_preview(today)

    @api.model
    def get_commission_save_summary(self, company_id, product_ids, order_id, line_ids):
        """Return the signed-in salesperson's own posted commission totals."""
        ledger = self.env['sales.commission.entry']
        company = self.env.companies.filtered(lambda item: item.id == company_id)
        if not company or not ledger.check_access_rights('read', raise_exception=False):
            return False
        if not self.check_access_rights('write' if order_id else 'create', raise_exception=False):
            return False

        products = self.env['product.product'].with_context(active_test=False).search([
            ('id', 'in', product_ids),
            ('detailed_type', '=', 'service'),
        ])
        if order_id and line_ids:
            lines = self.env['sale.order.line'].search([
                ('id', 'in', line_ids),
                ('order_id', '=', order_id),
                ('display_type', '=', False),
                ('is_downpayment', '=', False),
                ('product_id.detailed_type', '=', 'service'),
            ])
            products |= lines.product_id
        selected = products.commission_category_id
        if not selected:
            return False

        categories = self.env['commission.category'].with_context(active_test=False).search([])
        today = fields.Date.context_today(self)
        month_start = today.replace(day=1)
        domain = [
            ('company_id', '=', company.id),
            ('user_id', '=', self.env.uid),
            ('entry_kind', '=', 'sale'),
            ('status', '=', 'earned'),
            ('date', '>=', month_start),
            ('date', '<=', today),
            ('category_name', 'in', categories.mapped('name')),
        ]
        # Salespeople can read their ledger without access to accounting moves.
        # Resolve the invoice filter separately, then aggregate under ledger record rules.
        posted_entries = ledger.sudo()._search(domain + [
            ('move_id.state', '=', 'posted'),
            ('move_id.move_type', 'in', ('out_invoice', 'out_refund')),
        ])
        totals = dict(ledger._read_group([
            ('id', 'in', posted_entries),
        ], ['category_name'], ['amount:sum']))
        names = dict.fromkeys(
            category.name for category in categories
            if category.active or category in selected or category.name in totals
        )
        selected_names = dict.fromkeys(selected.mapped('name'))
        body = [
            _('Total monthly commission — %s',
              format_amount(self.env, self._own_monthly_commission(company, today), company.currency_id)),
            '',
            _('Net commission from posted invoices and credit notes · %s',
              format_date(self.env, month_start, date_format='MMMM y')),
            '',
            *(f'{name} — {format_amount(self.env, totals.get(name, 0.0), company.currency_id)}'
              for name in names),
            '',
            _('Commission categories on this order: %s', ', '.join(selected_names)),
        ]
        platinum = categories.filtered(lambda item: item.active and item.name.strip().casefold() == 'platinum')[:1]
        if platinum and any(name.casefold() != 'platinum' for name in selected_names):
            body += ['', _('If a %s option suits your customer, consider offering it for a chance to earn more commission.',
                           platinum.name)]
        elif not platinum:
            body += ['', _('If a higher category suits your customer, consider offering it for a chance to earn more commission.')]
        return '\n'.join(body)
