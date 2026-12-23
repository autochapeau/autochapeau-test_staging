from lxml import etree

from odoo import api, models


class AccountMove(models.Model):
    _inherit = "account.move"

    @api.model
    def _l10n_sa_get_qr_code(self, company_id, unsigned_xml, x509_cert, signature, is_b2c=False):
        # The translated company display name can differ from the legal name in UBL.
        seller = etree.fromstring(unsigned_xml).findtext(
            "./cac:AccountingSupplierParty/cac:Party/cac:PartyLegalEntity/cbc:RegistrationName",
            namespaces=self.env["account.edi.xml.ubl_21.zatca"]._l10n_sa_get_namespaces(),
        )
        move = self.with_context(sa_ubl_seller_name=seller)
        return super(AccountMove, move)._l10n_sa_get_qr_code(
            company_id, unsigned_xml, x509_cert, signature, is_b2c
        )

    def _l10n_sa_get_qr_code_encoding(self, tag, field, int_length=1):
        if tag == 1 and self.env.context.get("sa_ubl_seller_name"):
            field = self.env.context["sa_ubl_seller_name"].encode()
        return super()._l10n_sa_get_qr_code_encoding(tag, field, int_length)
