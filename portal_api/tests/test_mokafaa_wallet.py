from inspect import unwrap

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestMokafaaWallet(TransactionCase):
    def setUp(self):
        super().setUp()
        self.company = self.env.company
        self.company.wallet_program_id = False
        self.portal_user = self.env["res.users"].with_context(
            no_reset_password=True, tracking_disable=True,
        ).create({
            "name": "Local wallet test",
            "login": "mokafaa-wallet-test@example.invalid",
            "groups_id": [(6, 0, [self.env.ref("base.group_portal").id])],
            "company_id": self.company.id,
            "company_ids": [(6, 0, [self.company.id])],
        })
        self.partner = self.portal_user.partner_id
        self.assertFalse(self.partner.wallet_card_id)
        self.program = self.env["loyalty.program"].search([
            ("active", "=", True),
            ("program_type", "=", "ewallet"),
            ("company_id", "in", [False, self.company.id]),
        ], limit=1)
        if not self.program:
            self.program = self.env["loyalty.program"].create({
                "name": "Wallet Test", "program_type": "ewallet", "company_id": self.company.id,
            })
        self.company.wallet_program_id = self.program

    def test_new_wallet_is_provisioned_once(self):
        card = self.partner._ensure_wallet_card(self.company)
        self.assertEqual(card, self.partner._ensure_wallet_card(self.company))
        self.assertEqual(card.partner_id, self.partner)
        self.assertEqual(card.points, 0)
        self.assertEqual(self.partner.wallet_card_id, card)

    def test_verified_one_riyal_is_credited_once_to_an_existing_account(self):
        card = self.partner._ensure_wallet_card(self.company)
        record = self.env["portal.mokafaa.redemption"].sudo().create({
            "reference": "test-mokafaa-reference",
            "provider_token_digest": "test-digest",
            "owner_id": self.portal_user.id,
            "card_id": card.id,
            "company_id": self.company.id,
            "currency_id": self.env.ref("base.SAR").id,
            "expires_at": fields.Datetime.now(),
            "state": "processing",
            "amount": 1,
        })
        with self.assertRaises(UserError):
            record._credit_verified()
        self.assertEqual(card.points, 0)

        record.write({"state": "verified", "redeemed_points": 250})
        self.assertEqual(record._credit_verified()["wallet_balance"], 1)
        self.assertEqual(record._credit_verified()["wallet_balance"], 1)
        self.assertEqual(self.partner.wallet_balance, 1)
        self.assertEqual(record.exchange_log_id.card_destination_id, card)
        self.assertEqual(record.exchange_log_id.amount, 1)
        self.assertEqual(
            self.partner.loyalty_exchange_log_ids.filtered(lambda row: row.type == "alrajhi_loyalty_exchange"),
            record.exchange_log_id,
        )

    def _fake_request(self, path, payload):
        from types import SimpleNamespace
        from unittest.mock import Mock

        return SimpleNamespace(
            env=self.env(user=self.portal_user),
            httprequest=SimpleNamespace(path=path, get_json=Mock(return_value=payload)),
        )

    def test_gift_providers_prepare_wallet_and_credit_once(self):
        from unittest.mock import patch
        from odoo.addons.portal_api.controllers import gift_wallet

        api = gift_wallet.GiftWalletAPI()
        for provider in ("mylist", "yougotagift"):
            with self.subTest(provider=provider):
                request = self._fake_request(f"/v1/{provider}/loyalty/redeem", {"code": "LOCAL-CARD"})
                with patch.object(gift_wallet, "request", request), \
                     patch.object(api, "_configuration"), \
                     patch.object(api, "_redeem_provider", side_effect=self._gift_result) as redeem, \
                     patch.object(type(self.env.cr), "commit"):
                    self.assertEqual(unwrap(api.redeem)(api)["code"], 200)
                    self.assertEqual(unwrap(api.redeem)(api)["code"], 200)
                redeem.assert_called_once()
        self.assertEqual(self.partner.wallet_card_id.points, 2)
        self.assertEqual(len(self.partner.loyalty_exchange_log_ids), 2)

    def _gift_result(self, *args):
        self.assertTrue(self.partner.wallet_card_id)
        return 1

    def test_ambiguous_gift_result_does_not_repeat_or_credit(self):
        from unittest.mock import patch
        from requests import Timeout
        from odoo.addons.portal_api.controllers import gift_wallet

        api = gift_wallet.GiftWalletAPI()
        request = self._fake_request("/v1/mylist/loyalty/redeem", {"code": "LOCAL-TIMEOUT"})
        with patch.object(gift_wallet, "request", request), \
             patch.object(api, "_configuration"), \
             patch.object(api, "_redeem_provider", side_effect=Timeout) as redeem, \
             patch.object(type(self.env.cr), "commit"):
            self.assertEqual(unwrap(api.redeem)(api)["code"], 409)
            self.assertEqual(unwrap(api.redeem)(api)["code"], 409)
        redeem.assert_called_once()
        self.assertEqual(self.partner.wallet_card_id.points, 0)

    def test_qitaf_prepares_wallet_before_redeem_and_credits_once(self):
        from unittest.mock import patch
        from odoo.addons.portal_api.controllers import qitaf_loyalty

        api = qitaf_loyalty.QitafLoyaltyAPI()
        request = self._fake_request("/v1/qitaf/loyalty/otp", {"phone": "966500000001"})
        with patch.object(qitaf_loyalty, "request", request), \
             patch.object(api, "generate_redemption_otp", return_value={"success": True}):
            challenge = unwrap(api.v1_qitaf_loyalty_otp)(api)
        self.assertEqual(challenge["code"], 200)
        self.assertTrue(self.partner.wallet_card_id)
        request.httprequest.get_json.return_value = {
            "otp": "0123", "amount": 1, "otp_token": challenge["otp_token"],
        }
        with patch.object(qitaf_loyalty, "request", request), \
             patch.object(api, "redeem_qitaf_points", return_value={
                 "success": True, "data": {"Amount": 1, "TransactionId": "local-qitaf"},
             }) as redeem, patch.object(type(self.env.cr), "commit"):
            self.assertEqual(unwrap(api.v1_qitaf_loyalty_redeem)(api)["code"], 200)
            self.assertEqual(unwrap(api.v1_qitaf_loyalty_redeem)(api)["code"], 200)
        redeem.assert_called_once()
        self.assertEqual(self.partner.wallet_card_id.points, 1)

    def test_hyperpay_prepares_missing_wallet_before_creating_checkout(self):
        from unittest.mock import patch

        topup = self.env["wallet.topup.request"].create({
            "partner_id": self.partner.id, "company_id": self.company.id,
            "amount": 1, "payment_brand": "visa",
        })
        checkout = self.env["portal.hyperpay.checkout"].sudo()
        params = self.env["ir.config_parameter"].sudo()
        with patch.object(type(checkout), "_configuration", return_value=("mock", params)), \
             patch.object(type(checkout), "_collection") as journal:
            journal.side_effect = lambda company: self.assertTrue(self.partner.wallet_card_id)
            result = checkout._prepare(self.portal_user, {"topup_id": topup.id, "brand": "visa"})
            self.assertEqual(result["mode"], "mock")
            self.assertTrue(self.partner.wallet_card_id)

    def test_internal_exchange_replay_does_not_debit_twice(self):
        from unittest.mock import patch
        from uuid import uuid4
        from odoo.addons.portal_api.controllers import loyalty

        program = self.env["loyalty.program"].create({
            "name": "Local loyalty exchange fixture", "program_type": "loyalty",
            "company_id": self.company.id,
            "reward_ids": [(0, 0, {
                "reward_type": "discount", "discount": 1, "discount_mode": "per_point",
                "required_points": 1,
            })],
        })
        points_card = self.env["loyalty.card"].with_context(loyalty_no_mail=True).create({
            "partner_id": self.partner.id, "program_id": program.id, "points": 10,
        })
        api = loyalty.LoyaltyAPI()
        request = self._fake_request("/v1/loyalty/exchange", {
            "reference": str(uuid4()), "points": 1,
        })
        with patch.object(loyalty, "request", request):
            result = unwrap(api.v1_loyalty_exchange)(api)
            self.assertEqual(result["code"], 200, result)
            self.assertEqual(unwrap(api.v1_loyalty_exchange)(api)["wallet_balance"], result["wallet_balance"])
        self.assertEqual(points_card.points, 9)
        self.assertEqual(len(self.partner.loyalty_exchange_log_ids), 1)

    def test_wallet_transfer_provisions_recipient_and_applies_once(self):
        from unittest.mock import patch
        from uuid import uuid4
        from odoo.addons.portal_api.controllers import transfer_balance

        recipient = self.env["res.users"].with_context(no_reset_password=True).create({
            "name": "Local transfer recipient", "login": "wallet-transfer@example.invalid",
            "groups_id": [(6, 0, [self.env.ref("base.group_portal").id])],
            "company_id": self.company.id, "company_ids": [(6, 0, [self.company.id])],
        }).partner_id
        recipient.phone = "966500000002"
        recipient.wallet_card_id.unlink()
        self.assertFalse(recipient.wallet_card_id)
        sender = self.partner._ensure_wallet_card(self.company)
        sender._portal_wallet_add(2)
        api = transfer_balance.TransferBalanceApi()
        request = self._fake_request("/v1/transfer_balance", {
            "mobile": "500000002", "amount": 1, "reference": str(uuid4()),
        })
        with patch.object(transfer_balance, "request", request):
            first = unwrap(api.v1_transfer_balance)(api)
            self.assertEqual(first["code"], 200, first)
            self.assertEqual(unwrap(api.v1_transfer_balance)(api), first)
            request.httprequest.get_json.return_value["amount"] = 2
            self.assertEqual(unwrap(api.v1_transfer_balance)(api)["code"], 422)
        self.assertEqual(sender.points, 1)
        self.assertEqual(recipient.wallet_card_id.points, 1)
        self.assertEqual(len(recipient.loyalty_exchange_log_ids), 1)
