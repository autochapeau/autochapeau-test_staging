"""Invoice attribution, agency liabilities and visible commission review context."""
from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError, UserError


class Users(models.Model):
    _inherit = 'res.users'

    commission_sales_ineligible = fields.Boolean(
        string='No commission on own sales orders',
        help='Keep personal invoice rows visible with zero commission. Team management commissions remain separate.')

    def write(self, values):
        if 'commission_sales_ineligible' in values and not (
                self.env.su or self.env.user.has_group('base.group_system')):
            raise AccessError(_('Only system administrators can change personal commission eligibility.'))
        return super().write(values)


class Order(models.Model):
    _inherit = 'sale.order'

    def _commission_agency_amount(self):
        self.ensure_one()
        if getattr(self, 'order_type', False) != 'extern':
            return 0.0
        return (self.commission_agency_total if 'commission_agency_total' in self._fields
                else getattr(self, 'commission_amount', 0.0))


class InvoiceLine(models.Model):
    _inherit = 'account.move.line'

    def _commission_agency_allocation(self):
        """Allocate the fixed order amount over invoiced net lines, including partial invoices."""
        self.ensure_one()
        orders = self.sale_line_ids.order_id
        if len(orders) != 1 or self.is_downpayment or getattr(self, 'is_service_advance', False):
            return 0.0
        order = orders
        amount = order._commission_agency_amount()
        if not amount:
            return 0.0
        if order.company_id != self.company_id:
            raise ValidationError(_('Agency commission requires the invoice and sales order in the same company.'))
        if order.amount_untaxed <= 0 or amount < 0 or amount > order.amount_untaxed:
            raise ValidationError(_('Agency commission must be between zero and the untaxed order total.'))
        if self.currency_id != order.currency_id:
            raise ValidationError(_('Agency commission needs the invoice and sales order in the same currency.'))
        # balance already carries company currency and the credit-note sign.
        currency = self.company_currency_id
        eligible = self.move_id.invoice_line_ids.filtered(lambda line: line.display_type == 'product'
            and not line.is_downpayment and not getattr(line, 'is_service_advance', False)
            and line.sale_line_ids.order_id == order).sorted('id')
        if self == eligible[-1:]:
            total = currency.round(-sum(eligible.mapped('balance')) * amount / order.amount_untaxed)
            return currency.round(total - sum(currency.round(-line.balance * amount / order.amount_untaxed) for line in eligible[:-1]))
        return currency.round(-self.balance * amount / order.amount_untaxed)

    def _commission_net_base(self):
        self.ensure_one()
        return -self.balance - self._commission_agency_allocation()


class Entry(models.Model):
    _inherit = 'sales.commission.entry'

    entry_kind = fields.Selection([('sale', 'Salesperson'), ('agency', 'Agency'),
                                   ('manager', 'Monthly management')], default='sale', required=True, index=True)
    source_invoice_id = fields.Many2one('account.move', readonly=True, ondelete='cascade', index=True)
    source_order_id = fields.Many2one('sale.order', readonly=True, ondelete='restrict', index=True)
    sale_order_ids = fields.Many2many('sale.order', compute='_compute_orders', store=True, string='Sales orders')
    team_leader_id = fields.Many2one(related='team_id.user_id', store=True, string='Team leader', index=True)
    discount_percent = fields.Float(string='Line discount %', readonly=True, digits=(16, 2))
    gross_base = fields.Monetary(string='Net before agency commission', readonly=True)
    agency_deduction = fields.Monetary(string='Agency commission deduction', readonly=True)
    agency_partner_id = fields.Many2one('res.partner', string='Agency salesperson', readonly=True)
    commission_agency_analytics = fields.Json(readonly=True, copy=False)
    sales_ineligible = fields.Boolean(string='Not eligible for own sales commission', readonly=True)
    _sql_constraints = [('agency_invoice_order_unique', 'unique(source_invoice_id, source_order_id, entry_kind)',
                         'An agency commission already exists for this invoice and order.')]

    @api.depends('invoice_line_id.move_id', 'source_invoice_id')
    def _compute_source_move(self):
        for entry in self:
            entry.move_id = entry.invoice_line_id.move_id or entry.source_invoice_id

    @api.depends('invoice_line_id.sale_line_ids.order_id', 'source_order_id')
    def _compute_orders(self):
        for entry in self:
            entry.sale_order_ids = entry.invoice_line_id.sale_line_ids.order_id | entry.source_order_id

    def _commission_partner(self):
        self.ensure_one()
        return self.agency_partner_id if self.entry_kind == 'agency' else self.user_id.partner_id

    def action_book_selected(self):
        """All-or-nothing booking through the same ACLs and idempotent accounting code."""
        action = self.action_accrue()
        return action if isinstance(action, dict) else {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_recalculate_unbooked(self):
        if not self.env.user.has_group('account.group_account_manager') or not self.env.user.has_group('sales_region_commission.group_admin'):
            raise AccessError(_('Finance and Commission Administrator access are required to recalculate unbooked invoices.'))
        self.check_access_rights('read')
        self.check_access_rule('read')
        invoices = self.move_id
        if self.filtered(lambda entry: not entry.move_id) or any(invoice.state != 'posted' for invoice in invoices):
            raise UserError(_('Select posted invoice commissions. Monthly management snapshots are separate.'))
        for invoice in invoices.sorted('id'):
            self.env.cr.execute('SELECT id FROM account_move WHERE id=%s FOR UPDATE', [invoice.id])
        entries = self.sudo().search([('move_id', 'in', invoices.ids)])
        if entries.accrual_move_id or entries.filtered('commission_booking_month') or self.sudo().search_count([('origin_id', 'in', entries.ids)]):
            raise UserError(_('Booked commissions and invoices linked to calculated credit notes retain their original snapshots.'))
        entries.unlink()
        invoices.sudo()._snapshot_commissions()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    @api.model
    def dashboard(self, month=False, team_id=False, period_type='month'):
        result = super().dashboard(month, team_id, period_type)
        # The rule ACLs enforce personal access; do not sudo the dashboard rules.
        rules = self.env['sales.commission.rule'].search([
            ('company_id', '=', self.env.company.id), ('date_from', '<=', result['date_end']),
            '|', ('date_to', '=', False), ('date_to', '>=', result['month'])])
        if not self.env.user.has_group('sales_region_commission.group_admin'):
            rules = rules.filtered(lambda r: (r.scope == 'people' and self.env.user in r._scope_users())
                or (r.scope == 'team' and self.env.user in (r.team_id.member_ids | r.team_id.user_id | r.team_id.commission_manager_id)))
        result['own_rules'] = [{
            'id': rule.id, 'name': rule.name, 'method': rule.calculation_method,
            'rate': rule.rate, 'basis': rule.commission_basis,
            'target_bonus': rule.apply_target_bonus and rule.commission_basis == 'invoice',
            'discount_adjustment': rule.apply_discount_adjustment and rule.commission_basis == 'invoice',
            'tiers': [{'category': (tier.category_id if tier._category_key()[0] == 'product'
                                    else tier.service_category_id).display_name,
                       'from': tier.achievement_from, 'to': tier.achievement_to, 'rate': tier.rate}
                      for tier in rule.tier_ids] if rule.commission_basis == 'invoice' else [
                          {'category': _('Team target value'), 'from': tier.achievement_from,
                           'to': tier.achievement_to, 'rate': tier.rate} for tier in rule.management_tier_ids],
        } for rule in rules]
        result['estimated_message'] = _('Estimated commission — subject to Finance review and approval.')
        return result


class Invoice(models.Model):
    _inherit = 'account.move'

    def _commission_snapshot_values(self, line, values):
        values = super()._commission_snapshot_values(line, values)
        values.update(discount_percent=line.discount, gross_base=values['base'])
        agency_analytics = {}
        if values.get('origin_id'):
            origin = self.env['sales.commission.entry'].sudo().browse(values['origin_id'])
            denominator = origin.invoice_line_id.amount_currency
            allocation = origin.agency_deduction * line.amount_currency / denominator if denominator else 0
            excluded = origin.sales_ineligible
            agency_analytics = origin.commission_agency_analytics or {}
        else:
            allocation = line._commission_agency_allocation()
            if allocation and len(line.sale_line_ids) == 1:
                agency_analytics = line.sale_line_ids.analytic_distribution or {}
            user = self.env['res.users'].browse(values.get('user_id'))
            excluded = bool(user.commission_sales_ineligible)
        values.update(agency_deduction=allocation, base=values['base'] - allocation,
                      sales_ineligible=excluded, commission_agency_analytics=agency_analytics)
        if excluded:
            values.update(rate=0, status='earned', note=_('No own-sales commission: salesperson eligibility checkbox is selected.'))
        return values

    def _snapshot_commissions(self):
        result = super()._snapshot_commissions()
        Entry = self.env['sales.commission.entry'].sudo()
        for invoice in self.sudo().filtered(lambda m: m.state == 'posted' and m.move_type in ('out_invoice', 'out_refund')):
            self.env.cr.execute('SELECT id FROM account_move WHERE id=%s FOR UPDATE', [invoice.id])
            entries = Entry.search([('move_id', '=', invoice.id), ('entry_kind', '=', 'sale')])
            buckets = defaultdict(lambda: Entry)
            for entry in entries:
                orders = entry.sale_order_ids
                if len(orders) == 1 and (entry.agency_deduction or orders._commission_agency_amount()):
                    buckets[orders.id] |= entry
            for order_id, lines in buckets.items():
                if Entry.search_count([('source_invoice_id', '=', invoice.id), ('source_order_id', '=', order_id), ('entry_kind', '=', 'agency')]):
                    continue
                order = self.env['sale.order'].browse(order_id)
                partner = getattr(order, 'agency_salesperson_id', self.env['res.partner'])
                origin = Entry
                if invoice.move_type == 'out_refund':
                    origin = Entry.search([('source_invoice_id', '=', invoice.reversed_entry_id.id),
                        ('source_order_id', '=', order_id), ('entry_kind', '=', 'agency')])
                    partner = origin.agency_partner_id if len(origin) == 1 else self.env['res.partner']
                amount = invoice.company_id.currency_id.round(sum(lines.mapped('agency_deduction')))
                legacy = invoice.move_type == 'out_invoice' and any(
                    not entry.agency_deduction and entry.invoice_line_id._commission_agency_allocation() for entry in lines)
                if legacy:
                    amount = invoice.company_id.currency_id.round(sum(entry.invoice_line_id._commission_agency_allocation() for entry in lines))
                account = order.analytic_account_id
                analytics = origin.commission_agency_analytics if origin else (
                    {str(account.id): 100} if account else {}
                )
                Entry.create({
                    'entry_kind': 'agency', 'source_invoice_id': invoice.id, 'source_order_id': order_id,
                    'company_id': invoice.company_id.id, 'date': invoice.invoice_date or invoice.date,
                    'team_id': order.team_id.id, 'agency_partner_id': partner.id,
                    'commission_agency_analytics': analytics,
                    'base': 0, 'gross_base': 0, 'rate': 0, 'amount': amount,
                    'status': 'earned' if partner and not legacy else 'review',
                    'note': (_('Historical salesperson snapshots predate the agency deduction. Finance must recalculate unbooked invoice commissions before booking.') if legacy
                             else _('Fixed agency commission from the posted sales invoice.') if partner
                             else _('Select one identifiable agency salesperson before booking.')),
                    'origin_id': origin.id if len(origin) == 1 else False,
                })
        return result
