from odoo import models
from odoo.addons.account_edi_ubl_cii.models.account_edi_common import FloatFmt


class InvoiceXml(models.AbstractModel):
    _inherit = "account.edi.xml.ubl_21.zatca"

    def _get_invoice_line_vals(self, line, line_id, taxes_vals):
        vals = super()._get_invoice_line_vals(line, line_id, taxes_vals)
        # Reversing a rounded discount percentage can change the exported unit
        # price. Use the invoice price directly for tax-exclusive fixed discounts.
        if (not line._uses_amount_discount() or not 0 < line.discount < 100
                or not line.quantity or line.price_unit <= 0 or vals.get("prepayment_vals")
                or any(t.price_include or t.amount_type != "percent" for t in line.tax_ids)):
            return vals
        gross = line.currency_id.round(line.price_unit * line.quantity)
        for allowance in vals["allowance_charge_vals"]:
            if allowance.get("allowance_charge_reason_code") == 95:
                # A fixed allowance has no percentage. Export the monetary
                # difference alone, since rounding a derived rate to two
                # decimals (BR-KSA-DEC-01) would change the invoice total.
                allowance.pop("multiplier_factor", None)
                allowance.pop("base_amount", None)
                allowance["amount"] = line.currency_id.round(gross - line.price_subtotal)
                vals["price_vals"]["price_amount"] = FloatFmt(line.price_unit, 1, 10)
        return vals
