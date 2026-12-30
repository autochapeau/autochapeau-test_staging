from odoo import models
from odoo.addons.account_edi_ubl_cii.models.account_edi_common import FloatFmt


class InvoiceXml(models.AbstractModel):
    _inherit = "account.edi.xml.ubl_21.zatca"

    def _get_invoice_line_vals(self, line, line_id, taxes_vals):
        vals = super()._get_invoice_line_vals(line, line_id, taxes_vals)
        # Reversing a rounded discount percentage can change the exported unit
        # price. Start with the undiscounted invoice price, excluding VAT for UBL.
        if (not line._uses_amount_discount() or not 0 < line.discount < 100
                or not line.quantity or line.price_unit <= 0 or vals.get("prepayment_vals")
                or any(t.amount_type != "percent" for t in line.tax_ids)):
            return vals
        unit = line.price_unit
        if any(t.price_include for t in line.tax_ids):
            # Keep unit precision through multiplication. Round only the line
            # amount, using the same taxes and currency as the invoice.
            unit = line.tax_ids.with_context(round=False, round_base=False).compute_all(
                unit, currency=line.currency_id, quantity=1.0,
                product=line.product_id, partner=line.partner_id,
                is_refund=line.move_id.move_type in ("out_refund", "in_refund"),
            )["total_excluded"]
        gross = line.currency_id.round(unit * line.quantity)
        for allowance in vals["allowance_charge_vals"]:
            if allowance.get("allowance_charge_reason_code") == 95:
                # A fixed allowance has no percentage. Export the monetary
                # difference alone, since rounding a derived rate to two
                # decimals (BR-KSA-DEC-01) would change the invoice total.
                allowance.pop("multiplier_factor", None)
                allowance.pop("base_amount", None)
                allowance["amount"] = line.currency_id.round(gross - line.price_subtotal)
                vals["price_vals"]["price_amount"] = FloatFmt(unit, 1, 10)
        return vals
