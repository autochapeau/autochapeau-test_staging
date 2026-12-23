from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestHyperPayCheckout(TransactionCase):
    def setUp(self):
        super().setUp()
        self.checkout = self.env["portal.hyperpay.checkout"].sudo().create({
            "owner_id": self.env.user.id,
            "checkout_id": "local-test-checkout",
            "merchant_reference": "local-test-order",
            "amount": 19.95,
            "currency_id": self.env.ref("base.SAR").id,
            "brand": "visa",
            "mode": "test",
            "entity_id": "test-entity",
        })
        self.success = {
            "result": {"code": "000.000.000"},
            "id": "local-test-payment",
            "amount": "19.95",
            "currency": "SAR",
            "paymentType": "DB",
            "paymentBrand": "VISA",
            "merchantTransactionId": self.checkout.merchant_reference,
        }
        config = patch.object(type(self.checkout), "_configuration", return_value=("test", self.env["ir.config_parameter"]))
        config.start()
        self.addCleanup(config.stop)

    def test_verified_once(self):
        with patch.object(type(self.checkout), "_gateway", return_value=self.success) as gateway:
            self.checkout._verify()
            self.checkout._verify()
        self.assertEqual(self.checkout.state, "verified")
        self.assertEqual(self.checkout.gateway_payment_id, self.success["id"])
        gateway.assert_called_once()

    def test_pending_result_does_not_mark_paid(self):
        with patch.object(type(self.checkout), "_gateway", return_value={"result": {"code": "000.200.000"}}):
            self.checkout._verify()
        self.assertEqual(self.checkout.state, "pending")
        self.assertFalse(self.checkout.gateway_payment_id)

    def test_approved_response_must_match_the_checkout(self):
        for field, wrong in [
            ("amount", "19.94"), ("currency", "USD"), ("paymentType", "PA"),
            ("paymentBrand", "MADA"), ("merchantTransactionId", "other-checkout"),
        ]:
            with self.subTest(field=field):
                with patch.object(type(self.checkout), "_gateway", return_value={**self.success, field: wrong}):
                    with self.assertRaises(UserError):
                        self.checkout._verify()
                self.assertEqual(self.checkout.state, "pending")
                self.assertFalse(self.checkout.gateway_payment_id)
