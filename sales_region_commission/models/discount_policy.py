from collections import defaultdict

from odoo import _, api, Command, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import float_round


class Rule(models.Model):
    _inherit = 'sales.commission.rule'

    discount_band_ids = fields.One2many(
        'sales.commission.discount.band', 'rule_id', string='Discount Policy', copy=True,
    )

    def action_add_standard_discount_bands(self):
        self.ensure_one()
        self.check_access_rights('write')
        self.check_access_rule('write')
        if self.commission_basis != 'invoice' or self.discount_band_ids:
            return
        bands = [
            Command.create({
                'kind': kind,
                'category_id': category_id if kind == 'product' else False,
                'service_category_id': category_id if kind == 'service' else False,
                'discount_from': start, 'discount_to': end, 'adjustment_percent': adjustment,
            })
            for kind, category_id in sorted(self._category_keys()) if category_id
            for start, end, adjustment in ((0, 0, 20), (0.01, 10, 0), (10.01, 20, -25))
        ]
        self.write({'apply_discount_adjustment': True, 'discount_band_ids': bands})

    def _commission_discount_adjustment(self, line):
        self.ensure_one()
        if not self.apply_discount_adjustment:
            return 0, False
        if not self.discount_band_ids:
            discount = float_round(line.discount, precision_digits=2)
            return (20 if discount == 0 else -25 if discount > 20 else 0), False
        product = line.product_id
        kind = 'service' if product.detailed_type == 'service' else 'product'
        category = product.commission_category_id if kind == 'service' else product.categ_id
        discount = line.move_id.commission_total_discount_percent
        band = self.discount_band_ids.filtered(
            lambda item: item._category_key() == (kind, category.id)
            and item.discount_from <= discount <= item.discount_to
        )
        return band.adjustment_percent if band else 0, True


class DiscountBand(models.Model):
    _name = 'sales.commission.discount.band'
    _description = 'Sales commission discount policy band'
    _order = 'kind, discount_from, id'

    rule_id = fields.Many2one('sales.commission.rule', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='rule_id.company_id', store=True, index=True)
    kind = fields.Selection(
        [('product', 'Product category'), ('service', 'Service category')],
        string='Category Type', required=True, default='product',
    )
    category_id = fields.Many2one('product.category', string='Product Category')
    service_category_id = fields.Many2one('commission.category', string='Service Category')
    discount_from = fields.Float(string='Discount From %', required=True, digits=(16, 2))
    discount_to = fields.Float(string='Discount To %', required=True, digits=(16, 2))
    adjustment_percent = fields.Float(string='Adjustment %', required=True, digits=(16, 2))
    payable_percent = fields.Float(
        string='Commission Payable %', compute='_compute_payable_percent', digits=(16, 2),
    )

    @api.depends('adjustment_percent')
    def _compute_payable_percent(self):
        for band in self:
            band.payable_percent = 100 + band.adjustment_percent

    @api.onchange('kind')
    def _onchange_kind(self):
        if self.kind == 'service':
            self.category_id = False
        else:
            self.service_category_id = False

    def _category_key(self):
        self.ensure_one()
        category = self.category_id if self.kind == 'product' else self.service_category_id
        return self.kind, category.id

    @api.constrains('rule_id', 'kind', 'category_id', 'service_category_id',
                    'discount_from', 'discount_to', 'adjustment_percent')
    def _check_discount_bands(self):
        for band in self:
            if not band._category_key()[1] or (band.category_id and band.service_category_id):
                raise ValidationError(_('Select only the category matching the discount band type.'))
            if not 0 <= band.discount_from <= band.discount_to <= 100 or band.adjustment_percent < -100:
                raise ValidationError(_('Use discount bounds between 0% and 100% and an adjustment of at least −100%.'))
        for rule in self.rule_id.sorted('id'):
            # Serialize concurrent changes to ranges of the same rule under repeatable read.
            self.env.cr.execute('UPDATE sales_commission_rule SET write_date = write_date WHERE id = %s', [rule.id])
            rule.invalidate_recordset(['discount_band_ids'])
            last_upper = defaultdict(lambda: -1)
            for band in rule.discount_band_ids.sorted('discount_from'):
                key = band._category_key()
                if band.discount_from <= last_upper[key]:
                    raise ValidationError(_('Discount bands for the same category must not overlap.'))
                last_upper[key] = band.discount_to


class Invoice(models.Model):
    _inherit = 'account.move'

    commission_total_discount_percent = fields.Float(
        compute='_compute_commission_total_discount_percent', digits=(16, 2),
    )

    @api.depends('company_id.sale_discount_product_id', 'invoice_line_ids.display_type',
                 'invoice_line_ids.quantity', 'invoice_line_ids.price_unit', 'invoice_line_ids.discount',
                 'invoice_line_ids.price_subtotal', 'invoice_line_ids.tax_ids', 'invoice_line_ids.product_id',
                 'invoice_line_ids.sale_line_ids', 'invoice_line_ids.is_downpayment')
    def _compute_commission_total_discount_percent(self):
        for move in self:
            gross = discount_amount = 0
            discount_applied = False
            for line in move.invoice_line_ids.filtered(
                lambda item: item.display_type == 'product' and not item.is_downpayment
                and not getattr(item, 'is_service_advance', False)
            ):
                if (line.product_id and line.product_id == move.company_id.sale_discount_product_id) or any(
                    sale_line._sale_discount_limit_is_amount_line() for sale_line in line.sale_line_ids
                ):
                    discount_amount += max(0, -line.price_subtotal)
                    discount_applied |= line.price_subtotal < 0
                    continue
                if line.quantity <= 0 or line.price_unit <= 0:
                    continue
                before = line.price_unit * line.quantity
                if line.tax_ids:
                    before = line.tax_ids.compute_all(
                        line.price_unit, currency=line.currency_id,
                        quantity=line.quantity, product=line.product_id,
                        partner=line.partner_id, is_refund=line.is_refund,
                    )['total_excluded']
                gross += before
                if line.discount > 0:
                    discount_applied = True
                    discount_amount += max(0, before - line.price_subtotal)
            percentage = float_round(discount_amount / gross * 100, precision_digits=2) if gross else 0
            # A small real discount must never fall in the exact-zero reward band.
            move.commission_total_discount_percent = (
                min(100, max(0.01, percentage)) if gross and discount_applied else 0
            )

    def _commission_snapshot_amounts(self, line, values):
        self.ensure_one()
        currency = self.company_id.currency_id
        if values.get('origin_id'):
            origin = self.env['sales.commission.entry'].browse(values['origin_id'])
            original = origin.invoice_line_id.amount_currency
            share = line.amount_currency / original if original else 0
            base_amount = currency.round(origin.commission_base_amount * share)
            net = currency.round(origin.amount * share)
            return {
                'commission_base_amount': base_amount, 'commission_discount_amount': currency.round(net - base_amount),
                'commission_adjustment_percent': origin.commission_adjustment_percent,
                'commission_invoice_discount': origin.commission_invoice_discount,
                'commission_invoice_discount_used': origin.commission_invoice_discount_used,
                'amount': net,
            }

        rule = self.env['sales.commission.rule'].browse(values.get('rule_id'))
        raw_base_amount = values['base'] * values['rate'] / 100
        base_amount = currency.round(raw_base_amount)
        adjustment, invoice_policy = 0, False
        if rule and values['status'] == 'earned' and not values.get('sales_ineligible'):
            adjustment, invoice_policy = rule._commission_discount_adjustment(line)
        if invoice_policy:
            delta = currency.round(base_amount * adjustment / 100)
            net = currency.round(base_amount + delta)
        else:
            # Keep the historical rounding for rules that still use line-based adjustment.
            net = currency.round(raw_base_amount * (1 + adjustment / 100))
            delta = currency.round(net - base_amount)
        return {
            'rate': values['rate'] * (1 + adjustment / 100),
            'commission_base_amount': base_amount, 'commission_discount_amount': delta,
            'commission_adjustment_percent': adjustment,
            'commission_invoice_discount': self.commission_total_discount_percent if invoice_policy else 0,
            'commission_invoice_discount_used': invoice_policy, 'amount': net,
        }


class Entry(models.Model):
    _inherit = 'sales.commission.entry'

    commission_base_amount = fields.Monetary(string='Base Commission', readonly=True)
    commission_discount_amount = fields.Monetary(string='Discount Adjustment', readonly=True)
    commission_adjustment_percent = fields.Float(string='Commission Adjustment %', readonly=True, digits=(16, 2))
    commission_invoice_discount = fields.Float(string='Invoice Discount %', readonly=True, digits=(16, 2))
    commission_invoice_discount_used = fields.Boolean(readonly=True)
