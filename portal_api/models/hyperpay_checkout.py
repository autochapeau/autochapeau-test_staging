import re
from decimal import Decimal, InvalidOperation
from uuid import uuid4

import requests

from odoo import api, fields, models
from odoo.exceptions import UserError

HOSTS = {"test": "https://eu-test.oppwa.com", "live": "https://eu-prod.oppwa.com"}
GATEWAY_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}")
SUCCESS_CODES = {"000.000.000", "000.100.110", "000.100.112"}
PENDING_CODES = {"000.200.000", "000.200.001", "000.200.100", "800.400.500"}
BRANDS = {"visa": ("VISA", "MASTER"), "mada": ("MADA",), "amex": ("AMEX",)}


class HyperPayCheckout(models.Model):
    _name = "portal.hyperpay.checkout"
    _description = "Website HyperPay Checkout"

    owner_id = fields.Many2one("res.users", required=True, ondelete="restrict")
    order_id = fields.Many2one("sale.order", ondelete="restrict")
    # wallet_topup depends on portal_api. Resolve the optional model at runtime.
    topup_id = fields.Integer()
    merchant_reference = fields.Char(required=True)
    checkout_id = fields.Char(required=True)
    gateway_payment_id = fields.Char()
    gateway_brand = fields.Char()
    allowed_brands = fields.Char()
    currency_id = fields.Many2one("res.currency", required=True)
    amount = fields.Monetary(required=True)
    brand = fields.Selection([(brand, brand) for brand in BRANDS], required=True)
    mode = fields.Selection([("mock", "Mock"), ("test", "Sandbox"), ("live", "Live")], required=True)
    entity_id = fields.Char()
    integrity = fields.Char()
    order_snapshot = fields.Json()
    loyalty_type = fields.Char(default="autochapeau")
    state = fields.Selection(
        [(name, name) for name in ("pending", "superseded", "review", "failed", "cancelled", "verified", "paid")],
        default="pending",
        required=True,
    )
    mock_result = fields.Selection(
        [(name, name) for name in ("paid", "failed", "cancelled", "pending")],
        default="pending",
    )

    _sql_constraints = [
        ("unique_checkout", "unique(checkout_id)", "HyperPay checkout already exists."),
        ("unique_payment", "unique(gateway_payment_id)", "HyperPay payment already exists."),
        ("unique_reference", "unique(merchant_reference)", "HyperPay reference already exists."),
    ]

    @api.model
    def _configuration(self):
        params = self.env["ir.config_parameter"].sudo()
        neutralized = params.get_param("database.is_neutralized") in ("True", "true", "1")
        mode = params.get_param("HyperPay.env_mode")
        if mode == "mock" and neutralized:
            return mode, params
        if mode in HOSTS and (mode != "live" or not neutralized):
            configured_url = params.get_param("HyperPay.url", "").rstrip("/")
            if configured_url in (HOSTS[mode], HOSTS[mode] + "/v1") and params.get_param("HyperPay.token"):
                return mode, params
        raise UserError("HyperPay checkout is unavailable.")

    @api.model
    def _brands_for(self, brand, params, cart):
        amex_enabled = params.get_param("HyperPay.amex_enabled") == "1"
        if not isinstance(brand, str) or brand not in BRANDS or (brand == "amex" and not amex_enabled):
            raise UserError("This payment method is unavailable.")
        brands = BRANDS[brand]
        return brands + BRANDS["amex"] if cart and brand == "visa" and amex_enabled else brands

    @api.model
    def _snapshot(self, order):
        return {
            "company": order.company_id.id,
            "salesperson": order.user_id.id,
            "currency": order.currency_id.id,
            "branch": order.branch_id.id,
            "slot": order.appointment_slot_id.id,
            "vehicle": order.vehicle_id.id,
            "lines": [
                [line.product_id.id, line.product_uom_qty, line.product_uom.id,
                 line.price_unit, line.discount, sorted(line.tax_id.ids),
                 [[detail.glass_type_id.id, detail.tint_percentage_id.id, detail.note or ""]
                  for detail in line.tint_detail_ids.sorted("id")]]
                for line in order.order_line.sorted("id")
            ],
        }

    @api.model
    def _order_preflight(self, order):
        if order.state not in ("draft", "sent"):
            raise UserError("Checkout requires an open quotation.")
        if any(line.product_id.detailed_type == "service" for line in order.order_line):
            slot = order.appointment_slot_id
            if (
                not order.vehicle_id or order.vehicle_id.partner_id != order.partner_id
                or not order.branch_id or not slot
                or slot.company_id != order.company_id
                or order.branch_id not in slot.department_ids
                or not slot.start_date or slot.start_date <= fields.Datetime.now()
                or len(slot.car_appointment_ids) >= slot.capacity
            ):
                raise UserError("Choose an available appointment before paying.")
        order._check_tint_details_for_confirmation()
        if hasattr(order, "_uses_discount_levels") and order._uses_discount_levels():
            seller = order.user_id
            if not seller or seller.share:
                configured = self.env["ir.config_parameter"].sudo().get_param(
                    f"HyperPay.salesperson_id.{order.company_id.id}", "",
                )
                seller = self.env["res.users"].sudo()
                if isinstance(configured, str) and configured.isdecimal():
                    seller = seller.browse(int(configured)).exists()
                if not seller or not seller.active or seller.share or order.company_id not in seller.company_ids:
                    raise UserError("Assign an internal website salesperson for this company.")
                order.user_id = seller
            if not seller.active or order.company_id not in seller.company_ids:
                raise UserError("The quotation salesperson is unavailable for this company.")
            order.with_user(seller).sudo()._check_discount_confirmation()
        elif "discount_approval_required" in order._fields and order.discount_approval_required:
            raise UserError("The quotation requires sales approval before checkout.")
        self._collection(order.company_id)

    @api.model
    def _collection(self, company):
        method = self.env["sale.collection.method"].sudo().search([
            ("company_id", "=", company.id), ("code", "=", "hyperpay"),
        ], limit=1)
        journal = method.resolve_journal() if method else False
        if not journal or not method.get_payment_method_line(journal):
            raise UserError("HyperPay accounting is unavailable for this company.")
        return method, journal

    @api.model
    def _prepare(self, user, data):
        mode, params = self._configuration()
        brand = data.get("brand")
        cart_id, topup_id = data.get("cart_id"), data.get("topup_id")
        brands = self._brands_for(brand, params, bool(cart_id))
        if bool(cart_id) == bool(topup_id):
            raise UserError("Select an order or wallet top-up.")
        loyalty_type = data.get("loyalty_type") or "autochapeau"
        if loyalty_type not in ("autochapeau", "alrajhi", "qitaf"):
            raise UserError("Invalid loyalty preference.")
        if data.get("wallet_amount") or data.get("donation_amount"):
            raise UserError("HyperPay split payments and donations are unavailable.")
        values = {
            "owner_id": user.id, "mode": mode, "brand": brand,
            "loyalty_type": loyalty_type, "allowed_brands": " ".join(brands),
        }
        if cart_id:
            order = self.env["sale.order"].sudo().search([
                ("cart_id", "=", cart_id), ("partner_id", "=", user.partner_id.id),
                ("state", "in", ["draft", "sent"]),
            ], limit=1)
            if not order:
                raise UserError("Quotation not found.")
            self.env.cr.execute("SELECT id FROM sale_order WHERE id = %s FOR UPDATE", [order.id])
            self._order_preflight(order)
            amount, currency = order.amount_total, order.currency_id
            values.update(order_id=order.id, order_snapshot=self._snapshot(order))
            target = ("order_id", "=", order.id)
        else:
            if type(topup_id) is not int or topup_id < 1 or "wallet.topup.request" not in self.env:
                raise UserError("Wallet top-up not found.")
            topup = self.env["wallet.topup.request"].sudo().browse(topup_id).exists()
            if (not topup or topup.partner_id != user.partner_id.commercial_partner_id
                    or topup.state != "pending" or topup.payment_brand != brand):
                raise UserError("Wallet top-up not found.")
            self.env.cr.execute("SELECT id FROM wallet_topup_request WHERE id = %s FOR UPDATE", [topup.id])
            topup.partner_id._ensure_wallet_card(topup.company_id)
            self._collection(topup.company_id)
            amount, currency = topup.amount, topup.company_id.currency_id
            values["topup_id"] = topup.id
            target = ("topup_id", "=", topup.id)
        if currency.name != "SAR" or not currency.compare_amounts(amount, 0) > 0:
            raise UserError("Checkout requires a positive SAR amount.")
        previous = self.search([target, ("state", "in", ["pending", "verified", "paid"])], limit=1)
        if previous:
            if (
                previous.state == "pending" and previous.owner_id == user
                and previous.brand == brand and previous.mode == mode
                and currency.compare_amounts(previous.amount, amount) == 0
                and (previous.order_snapshot or None) == values.get("order_snapshot")
                and previous.loyalty_type == loyalty_type
            ):
                return previous._widget()
            if previous.state != "pending" or previous.owner_id != user or previous.mode != mode:
                raise UserError("An existing checkout needs to be resolved first.")
            # Keep the gateway reference: replacing a session does not cancel it at HyperPay.
            previous.state = "superseded"
            previous.flush_recordset(["state"])

        merchant_reference = "AC-" + uuid4().hex
        entity_id = params.get_param("HyperPay.entityIdMada" if brand == "mada" else "HyperPay.entityId")
        values.update(amount=amount, currency_id=currency.id, merchant_reference=merchant_reference)
        if mode == "mock":
            values["checkout_id"] = "mock-" + uuid4().hex
        else:
            if not entity_id:
                raise UserError("The selected HyperPay method is not configured.")
            form = {
                "entityId": entity_id, "amount": f"{amount:.2f}", "currency": currency.name,
                "paymentType": "DB", "merchantTransactionId": merchant_reference, "integrity": "true",
            }
            partner = user.partner_id
            given, _, surname = (partner.name or "").strip().partition(" ")
            optional = {
                "customer.email": partner.email, "customer.givenName": given,
                "customer.surname": surname, "billing.street1": partner.street,
                "billing.city": partner.city, "billing.state": partner.state_id.name,
                "billing.country": partner.country_id.code, "billing.postcode": partner.zip,
            }
            form.update({key: value for key, value in optional.items() if value})
            if mode == "test":
                form["testMode"] = "INTERNAL"
            response = self._gateway("POST", mode, params, "/checkouts", data=form)
            checkout_id, integrity = response.get("id"), response.get("integrity")
            if (
                response.get("result", {}).get("code") != "000.200.100"
                or not isinstance(checkout_id, str) or not GATEWAY_ID.fullmatch(checkout_id)
                or not isinstance(integrity, str)
                or not re.fullmatch(r"sha(?:256|384|512)-[A-Za-z0-9+/]+=*", integrity)
            ):
                raise UserError("HyperPay could not prepare checkout.")
            values.update(checkout_id=checkout_id, integrity=integrity, entity_id=entity_id)
        return self.create(values)._widget()

    def _widget(self):
        return {
            "id": self.checkout_id, "mode": self.mode, "brands": self.allowed_brands or " ".join(BRANDS[self.brand]),
            "amount": self.amount, "integrity": self.integrity or None,
            "widgetUrl": HOSTS.get(self.mode, "") + "/v1/paymentWidgets.js" if self.mode != "mock" else None,
        }

    @api.model
    def _gateway(self, method, mode, config, path, **kwargs):
        try:
            response = requests.request(
                method, HOSTS[mode] + "/v1" + path, timeout=(4, 10),
                headers={"Authorization": "Bearer " + config.get_param("HyperPay.token")},
                allow_redirects=False, **kwargs,
            )
            data = response.json()
        except (requests.RequestException, ValueError):
            raise UserError("HyperPay did not return a payment result. Check the existing payment again.") from None
        if not isinstance(data, dict) or not isinstance(data.get("result"), dict):
            raise UserError("HyperPay returned an unexpected payment result.")
        return data

    @api.model
    def _owned_checkout(self, checkout_id, user):
        if not isinstance(checkout_id, str) or not GATEWAY_ID.fullmatch(checkout_id):
            raise UserError("Invalid checkout reference.")
        checkout = self.search([("checkout_id", "=", checkout_id), ("owner_id", "=", user.id)], limit=1)
        if not checkout:
            raise UserError("Checkout not found.")
        self.env.cr.execute("SELECT id FROM portal_hyperpay_checkout WHERE id = %s FOR UPDATE", [checkout.id])
        checkout.invalidate_recordset()
        return checkout

    def _verify(self):
        if self.state not in ("pending", "superseded"):
            return
        mode, params = self._configuration()
        if self.mode != mode:
            raise UserError("Checkout environment has changed. Contact support.")
        if mode == "mock":
            if self.mock_result == "paid":
                self.write({
                    "state": self._verified_state(),
                    "gateway_payment_id": "mock-payment-" + self.merchant_reference,
                    "gateway_brand": BRANDS[self.brand][0],
                })
            elif self.mock_result in ("failed", "cancelled"):
                self.state = self.mock_result
            return

        response = self._gateway(
            "GET", mode, params, f"/checkouts/{self.checkout_id}/payment",
            params={"entityId": self.entity_id},
        )
        code = response["result"].get("code")
        if code in PENDING_CODES:
            return
        if code not in SUCCESS_CODES:
            # Ambiguous technical or risk-review responses must remain open for reconciliation.
            if isinstance(code, str) and code.startswith(("100.100.", "100.390.", "800.100.")):
                self.state = "failed"
            return
        try:
            remote_amount = Decimal(str(response.get("amount")))
        except InvalidOperation:
            remote_amount = None
        remote_id = response.get("id")
        allowed_brands = self.allowed_brands.split() if self.allowed_brands else BRANDS[self.brand]
        if (
            not isinstance(remote_id, str) or not GATEWAY_ID.fullmatch(remote_id)
            or remote_amount is None or not remote_amount.is_finite()
            or remote_amount != Decimal(f"{self.amount:.2f}")
            or response.get("currency") != self.currency_id.name
            or response.get("merchantTransactionId") != self.merchant_reference
            or response.get("paymentType") != "DB"
            or response.get("paymentBrand") not in allowed_brands
        ):
            raise UserError("The gateway result does not match this checkout. Contact support.")
        self.write({
            "gateway_payment_id": remote_id,
            "gateway_brand": response["paymentBrand"],
            "state": self._verified_state(),
        })

    def _verified_state(self):
        if self.state != "superseded":
            return "verified"
        if self.order_id:
            target = ("order_id", "=", self.order_id.id)
        elif self.topup_id:
            target = ("topup_id", "=", self.topup_id)
        else:
            return "review"
        other_active = self.search_count([
            target, ("id", "!=", self.id), ("state", "in", ["pending", "verified", "paid"]),
        ])
        return "review" if other_active else "verified"

    def init(self):
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS portal_hyperpay_active_order
                ON portal_hyperpay_checkout (order_id)
                WHERE order_id IS NOT NULL AND state IN ('pending', 'verified', 'paid')
        """)
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS portal_hyperpay_active_wallet
                ON portal_hyperpay_checkout (topup_id)
                WHERE topup_id > 0 AND state IN ('pending', 'verified', 'paid')
        """)

    def _summary(self):
        order = self.order_id
        result = {
            "state": self.state,
            "amount": self.amount,
            "currency": self.currency_id.name,
            "flow": "order" if order else "wallet",
            "order": order.name or None,
            "appointment_id": order.appointment_id.id or None,
        }
        if self.state == "paid" and self.mode == "live":
            # Stable reporting ID independent of the payment gateway's checkout and payment IDs.
            result["conversion"] = {
                "transaction_id": f"order-{order.id}" if order else f"wallet-{self.topup_id}",
                "value": self.currency_id.round(
                    self.amount - order.amount_tax if order else self.amount
                ),
                "tax": order.currency_id.round(order.amount_tax) if order else 0,
                "items": [
                    {
                        "item_id": str(line.product_id.id),
                        "price": order.currency_id.round(line.price_subtotal / line.product_uom_qty),
                        "quantity": line.product_uom_qty,
                    }
                    for line in order.order_line
                    if not line.display_type and line.product_id and line.product_uom_qty > 0
                    and line.price_subtotal >= 0
                ] if order else [],
            }
        return result
