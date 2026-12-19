from odoo.exceptions import ValidationError
from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestAgencySalesperson(TransactionCase):
    def test_agency_salesperson_can_save_without_required_customer_details(self):
        partners = self.env["res.partner"]
        with Form(partners, view="base.view_partner_form") as form:
            form.name = "Agency salesperson from Contacts"
            form.company_type = "company"
            form.contact_partner_type = "agency_salesperson"
            contact = form.save()
        self.assertTrue(contact.is_company)
        self.assertFalse(contact.mobile or contact.street or contact.vat or contact.company_registry)
        self.assertTrue(contact.ref)

        with self.assertRaisesRegex(ValidationError, "Tax ID"), self.env.cr.savepoint():
            contact.contact_partner_type = "supplier"

    def test_agency_salesperson_can_save_from_the_simple_form_without_email(self):
        partners = self.env["res.partner"].with_context(
            default_is_company=True, default_contact_partner_type="agency_salesperson",
        )
        form = Form(partners, view="base.view_partner_simple_form")
        form.name = "Agency salesperson from the simple form"
        contact = form.save()
        self.assertEqual(contact.contact_partner_type, "agency_salesperson")
        self.assertTrue(contact.is_company)
        self.assertFalse(contact.email or contact.mobile or contact.street or contact.vat or contact.company_registry)
