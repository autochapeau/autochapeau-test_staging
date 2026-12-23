import json
from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged

from ..controllers import sale_order, tabby


@tagged("post_install", "-at_install")
class TestWebsiteCartAuthorization(TransactionCase):
    def setUp(self):
        super().setUp()
        self.orders = self.env["sale.order"].sudo()
        self.owner, self.other = self.env["res.partner"].sudo().create([
            {"name": "Local Cart Owner QA"},
            {"name": "Local Cart Other QA"},
        ])
        self.cart = self.orders.create({
            "partner_id": self.owner.id,
            "cart_id": "local-qa-cart-authorized",
            "order_type": "intern",
        })

    def test_lookup_scopes_current_and_requested_cart_to_owner(self):
        self.assertEqual(self.orders._find_partner_draft_cart(self.owner), self.cart)
        self.assertEqual(self.orders._find_partner_draft_cart(self.owner, self.cart.cart_id), self.cart)
        self.assertFalse(self.orders._find_partner_draft_cart(self.other))
        self.assertFalse(self.orders._find_partner_draft_cart(self.other, self.cart.cart_id))

    def _request_for(self, partner, **data):
        orders = self.orders

        class RequestEnvironment:
            user = SimpleNamespace(partner_id=partner)

            def __getitem__(self, model):
                if model == "sale.order":
                    return orders
                raise AssertionError(f"Unexpected model access: {model}")

        return SimpleNamespace(
            env=RequestEnvironment(),
            httprequest=SimpleNamespace(data=json.dumps(data).encode()),
        )

    def test_coupon_requires_owned_cart_before_evaluating_the_code(self):
        handler = unwrap(sale_order.SaleOrderAPI.v1_shop_apply_coupon)
        data = {"cart_id": self.cart.cart_id, "coupon": "TEST-COUPON"}
        with patch.object(type(self.orders), "_try_apply_code") as apply_code:
            with patch.object(sale_order, "request", self._request_for(self.other, **data)):
                self.assertEqual(handler(sale_order.SaleOrderAPI())["code"], 422)
            apply_code.assert_not_called()

            apply_code.return_value = {"error": "Test coupon reached the owned cart"}
            with patch.object(sale_order, "request", self._request_for(self.owner, **data)):
                result = handler(sale_order.SaleOrderAPI())
            self.assertEqual(result["message"], "Test coupon reached the owned cart")
            apply_code.assert_called_once_with("TEST-COUPON")

    def test_tabby_rejects_unowned_cart_before_provider_request(self):
        handler = unwrap(tabby.Tabby.v1_payment)
        request = self._request_for(self.other, cart_id=self.cart.cart_id, amount=1)
        with patch.object(tabby, "request", request), patch.object(tabby.requests, "post") as post:
            self.assertEqual(handler(tabby.Tabby())["code"], 422)
            post.assert_not_called()
