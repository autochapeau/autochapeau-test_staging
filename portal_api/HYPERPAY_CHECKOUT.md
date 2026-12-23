# Website HyperPay checkout

## Local preview

The December 22 frontend branch runs on `http://localhost:4173` using Next.js. Its ignored `.env.local` points to Odoo through the existing loopback tunnel at `http://127.0.0.1:8069`, selects `autochapeau_prod_test`, and enables mutations on that local database.

Odoo owns checkout creation, gateway verification, and settlement. The browser submits a cart or wallet request identifier and renders the hosted widget from the parameters Odoo returns. Next.js passes the customer's Odoo session through the same-origin API. Gateway requests use the Odoo server configuration. Retire the previous gateway and credential proxies together with the old direct HyperPay confirmation endpoints when rolling this out.

## API contract

The endpoints below return Odoo JSON-RPC envelopes. The `result.code` field is the application status.

| Endpoint | Input | Outcome |
| --- | --- | --- |
| `POST /v1/hyperpay/checkout` | Owned `cart_id` or integer `topup_id`, plus `brand` | Reserve or reopen the checkout. Return checkout ID, mode, amount, enabled brands and widget URL/integrity when applicable. |
| `POST /v1/hyperpay/confirm` | `id` from the stored checkout | Verify the gateway result and settle once. Return state, amount, currency, flow and order/appointment identifiers when present. |
| `POST /v1/hyperpay/mock` | `id`, `outcome` | Simulate paid, failed, cancelled or pending on an owned checkout in a neutralized database with mock mode enabled. |

Wallet top-up starts with `POST /v1/wallet/topup/prepare`. An authenticated checkout belongs to one Odoo user and either one sale order or one wallet request. The gateway charge uses the server-side amount, currency, brand and reference. Checkout and gateway payment identifiers are unique. Row locks serialize confirmations. The accounting savepoint preserves the `verified` state when posting needs review. The site displays that state as pending.

A successfully posted order payment confirms its quotation through Odoo's normal workflow. Odoo creates the linked appointment when the order includes a vehicle and an appointment slot. Invoice creation follows the existing Odoo service workflow. When the invoice is posted, the split-payment hooks reconcile the recorded payment against it.

## Local settings and tests

- Set `HyperPay.env_mode=mock` on the neutralized local database. Keep the Docker network internal.
- Enable the company's existing HyperPay collection method and confirm its inbound journal configuration. For quotations without an internal salesperson under managed discount approval, set `HyperPay.salesperson_id.<company-id>` to the website's assigned internal salesperson.
- `portal_api.allow_test_otp=1` activates silent trial signup only on a neutralized database. The local send-OTP route signals trial mode and skips SMS. The website submits the existing trial code in the background. Password login uses the normal Odoo authentication flow.
- Upgrade `portal_api` and `wallet_topup`. Install `wallet_topup` first if the restored database does not have it. The schema update creates `portal.hyperpay.checkout` and its uniqueness constraints and indexes.
- Run the Odoo regression tests with `--test-enable --test-tags /portal_api:TestHyperPayCheckout`. The tests stub gateway calls and cover repeated verification, pending responses, and mismatched payment fields.

## Merchant validation and rollback

- Before Sandbox validation, get Sandbox values for `HyperPay.token`, `HyperPay.entityId`, `HyperPay.entityIdMada` and `HyperPay.url`. Use `HyperPay.env_mode=test` and allow only the approved Sandbox gateway through a restricted outbound connection. Use synthetic customer details and test cards.
- Odoo serves visa/mastercard and mada through separate selections. Enable `HyperPay.amex_enabled=1` for the order card widget only when the merchant confirms AMEX on its card entity.
- This version handles the browser return and server-side status request. Merchant webhooks, unattended reconciliation after an ambiguous provider response, refunds, and HyperPay combined with wallet or donations still require implementation or merchant validation.
- Live activation requires verified merchant configuration, Sandbox acceptance, a review of the existing website consumers, and approval for deployment. The neutralized database rejects live mode.
- To pause new checkouts, disable the frontend payment entry points together with the checkout-creation route. Keep unsettled checkout rows and the credentials needed to reconcile them. For a local rollback, stop the preview, restore the prior local application code, and retain the payment and audit data for review.

## Mokafaa and wallet provisioning

Website signup creates the active eWallet card before committing the user. Use the company’s default eWallet program. A single eligible active program may be used when no default is configured. For existing accounts, the Mokafaa and HyperPay flows create a missing wallet before crediting it. The Next.js wallet card/mada options are enabled on this preview with `NEXT_PUBLIC_WALLET_CARD_TOPUP=1`.

A Mokafaa authorization is tied to the authenticated Odoo user and their wallet. The browser receives an opaque application reference. Odoo keeps the provider token server-side, records the debit attempt before contacting the provider, and credits the wallet only after a confirmed result. A retry of the same completed request returns the existing result. An ambiguous response keeps its reference for reconciliation and blocks another debit until reviewed. Confirm the merchant response and reconciliation contract before enabling this integration on live.

The existing static Mokafaa signing-key files were removed from the checkout and preserved in a restricted local directory. Treat tracked keys as exposed. Rotate with the provider and mount the replacement on Odoo at `/run/secrets/mokafaa_signing_key` before enabling accruals. The user-facing Next.js proxy blocks the standalone reward endpoint.

A historical debit must be reconciled against the original merchant transaction and Odoo wallet history. Do not repeat the redemption to repair it.

## Wallet redemption controls

MyList and YouGotaGift redeem through authenticated Odoo endpoints. The browser sends the card code, Odoo provisions the wallet, and the provider result supplies the credit amount. The old amount-only credit endpoints and gift credential endpoints are retired. Qitaf binds the OTP challenge to the originating Odoo account and validates the amount and transaction reference returned by the provider. Its standalone rewards endpoint is retired in favor of the invoice workflow.

A redemption is reserved before the provider call. Successfully verified results can complete wallet accounting on retry without submitting another debit. Unknown results stay in review. Match them against the merchant records before crediting or allowing a new debit. Do not use a production provider to run these tests. Gift-card and Qitaf adapters reject live calls on a neutralized database.

The Qitaf client private key has been removed from the site's static path. Rotate the previously tracked key before enabling Qitaf. Mount the replacement certificate and key privately and configure `qitaf.client_cert_file`, `qitaf.client_key_file` and, when applicable, `qitaf.ca_file`. A private CA for the back-office card terminal can be configured with `sale_split_payment.card_terminal_ca_file`.
