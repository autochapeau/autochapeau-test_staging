from odoo import api, models
from odoo.tools import float_compare


_DISCOUNT_LIMIT_WATCHED = ("discount", "price_unit", "product_id", "product_uom_qty", "product_uom", "order_id",
                           "display_type", "is_loyalty_redeem_line")


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    def _sale_discount_limit_skip(self):
        """Skip system/loyalty lines that are not manual salesperson discounts."""
        self.ensure_one()
        if self.display_type:
            return True
        if "is_loyalty_redeem_line" in self._fields and self.is_loyalty_redeem_line:
            return True
        return False

    def _sale_discount_limit_is_amount_line(self):
        """Discount button lines: negative price, not a percent on the product line."""
        self.ensure_one()
        if self._sale_discount_limit_skip():
            return False
        discount_product = self.order_id.company_id.sale_discount_product_id
        if discount_product and self.product_id == discount_product:
            return True
        return float_compare(self.price_unit, 0.0, precision_digits=2) < 0

    def _sale_discount_limit_base_amount(self):
        self.ensure_one()
        return (self.price_unit or 0.0) * (self.product_uom_qty or 0.0)


    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        lines.order_id._reset_discount_approval()
        return lines

    def write(self, vals):
        if not set(vals).intersection(_DISCOUNT_LIMIT_WATCHED):
            return super().write(vals)
        orders = self.order_id
        orders._discount_lock()
        result = super().write(vals)
        (orders | self.order_id)._reset_discount_approval()
        return result

    def unlink(self):
        orders = self.order_id
        orders._discount_lock()
        result = super().unlink()
        orders._reset_discount_approval()
        return result
