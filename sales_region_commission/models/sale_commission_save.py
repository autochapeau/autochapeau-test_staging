from odoo import _, api, fields, models
from odoo.tools import format_amount, format_date


class SaleOrder(models.Model):
    _inherit = 'sale.order'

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
