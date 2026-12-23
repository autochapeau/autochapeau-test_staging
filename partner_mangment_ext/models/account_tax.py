from odoo import models


class AccountTax(models.Model):
    _inherit = "account.tax"

    def _use_exact_discount_base(self, amount, currency):
        # Keep sub-currency precision until VAT is computed. Included taxes
        # already start from the final gross amount and need normal rounding.
        return (
            self and currency and currency.round(amount) != amount
            and all(t.amount_type == "percent" and not t.price_include for t in self)
        )

    def _compute_taxes_for_single_line(self, base_line, *args, **kwargs):
        values, taxes = super()._compute_taxes_for_single_line(base_line, *args, **kwargs)
        if (base_line.get("extra_context") or {}).get("exact_amount_discount"):
            values["price_subtotal"] = base_line["currency"].round(values["price_subtotal"])
        return values, taxes
