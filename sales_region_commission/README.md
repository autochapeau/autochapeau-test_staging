# Sales Commission Studio — Odoo 17

Independent sales commission ledger, monthly regional targets and an OWL dashboard. Existing technician/employee settlements in `commission` remain separate; this addon reuses its service categories. Version 17.0.2.0.0 adds configurable expense/payable accruals; it does not create payroll or payments.

Version **17.0.4.0.0** includes an app icon, a comprehensive Arabic/English handbook, app-scoped right navigation and automatic regional visibility from Sales Team Leader.

## Configuration

### Custom target periods and dated target preview (17.0.6.2.0)

**Custom date range** allows any inclusive Date From / Date To, including periods crossing months or years. Calendar types retain their automatic ends. Amount and allocated shares apply to the entire target period; invoice achievement uses its full net posted sales and full individual share. Overlap is rejected across all period types for the same team/company. Duplicate preserves a custom period's day count, shares and notes and advances to the next available continuous interval. Existing target dates, shares, ledger snapshots and accrual entries are retained on upgrade.

**Selected Period Target Total** follows the rule's dates instead of today's month. For bounded rules it sums full accessible shares from overlapping periods, without proration; an open-ended rule previews the target covering Date From. This aggregate is explanatory and does not replace the individual target selected by each invoice date. Calendar dashboard filters allocate custom targets by covered days, preserving month-based allocation for calendar targets and avoiding parent/child double counting on each covered day.

### Shared rules and category tiers (17.0.6.0.0)

Choose **Salespeople** to select several users, or **Sales team** to apply a rule to orders assigned to one exact team. Team rules do not automatically include child teams. An explicit personal rule takes priority over a team rule for the same category/date. Overlapping active rules within the same scope and category are rejected.

The full-width **Achievement Tiers** table accepts both product and service category rows. Every row has its own category, achievement bounds and commission percentage. Bounds may repeat across different categories; bounds for the same category cannot overlap. Zero upper bound means unlimited. Without tiers, the rule's fixed category and percentage apply. With tiers, a category without a matching achievement band earns zero, retaining existing behavior.

Achievement always uses the source salesperson's individual target and their posted sales for the relevant team and target period, including when a rule covers several people. The displayed selected-target total respects the viewer's existing target access. Existing single-person rules and their tiers are migrated into the new selectors on module upgrade; posted commission snapshots and accounting entries retain their captured values. Upgrade the addon and refresh the browser.

1. Install `sales_region_commission` on the intended database in an offline maintenance window. Dependencies: `sale_management`, `account`, `commission` and their existing dependencies.
2. Open Settings / Users & Companies / Users and use the dedicated **Commission Access** tab. A system administrator selects No access, Salesperson, Region manager or Commission administrator. The duplicate generated selector in Access Rights is hidden. Existing users are not automatically granted access.
3. An administrator configures **Regions and teams** using CRM sales teams: Region → Subregion → Branch. Set the company, parent region and **Team Leader**, then assign salespeople as team members. With the **Region manager** commission role, a leader automatically receives that team and its descendants. **Commission manager** is optional additional scope. Leadership supplies scope but never grants a commission role.
4. Configure dated rules per salesperson: exact `Product Category` for goods, existing `Commission Category` for services (VIP / Platinum / Gold, etc.). Assign service categories on product variants using the existing field. Rates accept 0–100%; overlapping active rules for the same company, person and category are rejected. Archive used rules rather than deleting them.
5. Set calendar or custom-date targets per team/company and allocate the full amount to members/managers. Fixed percentages do not require a target to choose a rate; tiered rules use the individual's target achievement. Parent and child targets are not added twice in the overview. A salesperson sees their own contribution against their accessible team target, not teammates' sales.

## Calculation policy

- Only posted customer invoices and customer credit notes generate entries. Draft invoices, quotations and vendor bills do not earn commissions. There is one snapshot per product invoice line; tax, payment-term and section lines are excluded.
- Attribution comes from the original sale order, not the invoice salesperson. Multiple orders on one invoice line must agree on salesperson, team and company. Missing/ambiguous attribution or a missing rule produces a visible **Needs review** entry with zero commission; posting is not blocked by a missing commission rule.
- Invoice base is the signed, posted untaxed line balance in company currency, after discounts. A copied rate and category label preserve the original calculation when rules/products change later.
- Credit notes created through Odoo's reversal flow retain an exact source-line reference, including repeated products. Partial credits use the original rate and proportional original commission. Full foreign-currency reversals reverse the original commission even if exchange rates changed; net invoiced reporting still uses posted company-currency balances. Older/manual credit notes use a unique matching original product/sale line when possible; ambiguous or absent links require review.
- Resetting an invoice to draft removes its snapshot. Reposting calculates it again using the then-applicable dated rule. Reset linked posted credit notes before resetting their original invoice. Cancelling removes the corresponding entries. Normal accounting locks and fiscal validations remain in force.
- **Calculate posted commissions** defaults to the current calendar year and accepts any date range for the selected company. It calculates missing entries and optionally retries review entries, while preserving already calculated snapshots. Within the selected period, it processes original invoices before credit notes. No historical financial documents are changed, and no backfill runs automatically on install.

## Access and dashboard

Server ACLs and record rules apply to lists, forms, exports, pivots and dashboard aggregates. Salespeople see their own entries; regional managers additionally see teams they lead or explicitly manage and their descendants; administrators see entries across their allowed companies. Rules/targets/hierarchy configuration is restricted to administrators. Leadership, parent, company, archive-state and explicit-manager changes clear rule caches immediately. Ordinary membership is not regional access. Ledger edits, manual creation and deletion are prohibited for all normal users, including commission administrators.

The dashboard includes month/team filters, net invoiced revenue, credit-note reductions, net commission, targets, achievement, daily activity, person-level totals and review counts. Ledger drilldowns preserve the selected scope. Loading, empty and error states are supported. Responsive layouts use CSS with logical properties for RTL compatibility. Accounting document access continues to depend on the user's normal accounting permissions.

## Validation

Run on a disposable restored database with outbound integrations isolated:

```sh
python odoo-bin -c test.conf -d TEST_DATABASE -i sales_region_commission --test-enable --test-tags /sales_region_commission --stop-after-init --no-http
```

The transaction suite covers posted net amounts, discounts/tax, service categories, effective dates, partial/full and repeated-product refunds, exchange-rate changes, reset/repost, idempotency, missing rules, ambiguous attribution, company isolation, role-based searches/dashboard aggregates, immediate manager revocation, write protection, targets, invalid hierarchy and historical retry. Test journals disable EDI only on their own fixtures; real fiscal settings are not modified.

Runtime test configurations, restored databases, local QA accounts and preview invoices belong under `outputs/`, outside the addon. Never deploy those fixtures or use sample test rates as business commission policy.


## Monthly accounting accruals

Open Accounting configuration in Commission Studio to enable accruals per company.
Configure a miscellaneous journal, a debit expense account and a credit liability
account for sales commissions. Set separate values in Agency commission accruals
for Extern orders.

With Commission Administrator and Accounting Administrator access, open
**Book monthly commissions** in Commission Studio, select a completed month
and post the journal entries. The wizard books eligible ledger rows for the
whole month. Each beneficiary and commission type gets one accounting entry
with expense amounts grouped by analytic distribution. Agency entries use the
order analytics and the agency salesperson as the journal partner. Amounts
without source analytics are shown as unallocated expense.

The ledger links each booked row to its monthly entry, also visible on the
invoice's Commission accounting tab. Credit notes carry negative commission and
use the original expense and payable accounts when already booked. Use a credit
note to adjust invoices included in a closed month. For late or backdated
commissions, select a later open month and **Include earlier unbooked
commissions**. Previously posted invoice-level accruals keep their existing
links and reversal workflow, and are excluded from monthly booking. Payment
and payable reconciliation use standard accounting workflows.

## Dedicated user access tab (17.0.2.1.0)

System administrators manage commission roles from res.users / Commission Access. Managed regions can be assigned directly in this tab with company validation; selecting a team already assigned to another explicit commission manager transfers only that additional assignment, including descendants. Sales Team Leader remains independent. Removing a role preserves team assignments but revokes regional data access through the actual security groups. Other sales/accounting memberships remain separate. The read-only Historical accrual booking indicator requires both Commission Administrator and Accounting Administrator; no accounting rights are granted by this tab. The underlying groups and record rules remain authoritative, including changes made through the standard technical group management screens.

## Guide and right-hand navigation (17.0.3.0.0)

Open **Commission Studio / Guide & help**. The guide starts in Arabic and switches to English without leaving the page. Nine illustrated topics cover the overview, ledger, monthly targets, dated rules, region hierarchy, service categories, user access, accounting configuration and historical calculation. Each includes steps, a practical note, an expandable screenshot and an **Open screen** shortcut. The screenshot dialog uses Odoo's standard dialog and keyboard/focus behavior.

The sidebar and Open screen links use the current user's server-filtered menu tree. All app users can read all nine Guide chapters and their fictional examples. This documentation visibility does not expose real records or administrative screen access. Salespeople and region managers retain four workspace screens and Guide; commission administrators additionally see permitted configuration screens. **User access** requires Settings administration; **Accounting configuration** continues to require the existing accounting/settings permissions. Links use the normal Odoo menu/action service and keep unsaved-form protection. Menus explicitly retain their security groups. This interface does not grant model or accounting access.

The sidebar stays on the right across the app's native lists, forms, dashboard and guide, highlights the current screen, and can collapse to an icon rail. On small screens it uses a compact rail and an expandable panel. Other Odoo apps retain their standard navigation and layout. Regions and teams opens its list before the setup form.

`static/description/icon.png` is an original generated app icon, also used on the dashboard, sidebar and guide. `static/src/guide/screens/` contains nine genuine screenshots from a local QA copy with fictional salespeople, products, rates and amounts. These static examples are bundled with the addon and may be publicly served as Odoo static assets; **never replace them with production records, employee commissions or credentials**. Screenshots do not populate or change business data. Install/update the addon and refresh the browser to load the new menu and asset bundle.


## Automatic leadership and complete handbook (17.0.4.0.0)

Region manager scope is the union of Sales Team Leader teams, optional explicit Commission manager assignments, and descendants. The role is still required: a salesperson who leads a team continues to see only personal entries. Allowed and currently selected companies bound the scope, including shared teams; archived leadership teams retain historical reporting. The dashboard includes empty leadership roots. Leadership changes revoke the old leader immediately unless a separate explicit assignment remains. No leadership fields or historical commission snapshots are rewritten during upgrade. Ordinary authorized sales-team configuration continues to control Team Leader; ordinary commission users cannot assign themselves leadership.

The user tab distinguishes **Automatic teams from Team Leader** (read-only) from **Additional managed regions / teams** (optional). Clearing additional assignments does not remove automatic leadership. Removing the commission manager role revokes regional access even if team assignments remain.

All nine Guide chapters are readable by every app user. Each chapter has screen instructions, a field/metric reference, a worked example and practical FAQ; Overview also provides a setup checklist. Examples cover discounts and VAT, mixed product/service rates, dated rule changes, partial/FX refunds, target rollups, role and leader scope, debit/credit accruals, and historical retry. Only permitted screens have Open screen links. Static examples never query business data.

## Fixed monthly salesperson commission

Set **Fixed Monthly Commission** on each salesperson's row in **Sales
Targets**. The target covering the last day of the month provides the
amount. The salesperson earns it once per month, even without any sales or
achievement. Use Calculate posted commissions to preview closed months in
the ledger. Book monthly commissions also calculates any pending fixed amounts
for the selected month and posts a separate expense line in the salesperson's
monthly journal entry. It uses the team's sales analytic account when
configured. The fixed amount is available for every month of a longer target,
while the target amounts measure sales. Enter the fixed amount before posting
the salesperson's monthly journal entry.

## Invoice discount policy

Open a Commission Rule and use **Add standard discount bands** to enable the
policy and create editable Product Category or Service Category bands for its
configured categories. The starting bands are 0% (+20% of base commission),
0.01–10% (100% of base commission), and 10.01–20% (75% of base commission).
Gaps between bands, including anything above the last band, pay base commission.

The discount percentage is total untaxed discounts divided by the invoice's
untaxed value before discount. Line discounts and fixed invoice discount lines
both contribute. Each category uses its own adjustment on the calculated
commission, including any achievement bonus. The ledger displays base commission,
signed discount adjustment, and net commission. Refunds use the original posted
snapshot. Existing enabled rules with no bands use their prior line-based
adjustment until configured.

## Discount limits and target adjustments

Set **Salesperson discount limits** in Commission Studio Configuration.
When a quotation exceeds the applicable limit, Confirm creates a review
activity for the sales team leader. The leader can then confirm the order.
A qualifying order appears in **Workspace → Excess discounts**. A Commission
Administrator can apply the full discount or only the amount above the
saved limit. For example, a 25% discount on an untaxed 10,000 order with a 20%
allowance adds 2,500 with the full option or 500 with the excess option.

A decision contributes once to the salesperson's target and the team total
for the order's confirmation period. The target displays the original amount,
the increase, and the adjusted total. The increase drops out when the order
is cancelled. Fixed discount lines are allocated in proportion to eligible
untaxed line values. The salesperson's allowance is captured at approval.
Previously applied legacy increases retain the excess-only choice.

## Automatic over-target bonus (17.0.6.5.0)

New tiered rules default to Automatic Over-target Bonus. Enter base commission
rates and keep the base tier applicable above target (To = 0 means unlimited).
The invoice salesperson's achievement, using their adjusted individual target,
adds 25% to commission at 135% through 150% inclusive and 50% above 150%.
For example, a 4% base becomes 5% or 6%. Customer-discount adjustments, when
enabled, combine multiplicatively with this bonus. Sales remain net of discounts
and excluding tax; refunds reduce achievement. Existing eligibility tiers remain
in force: a missing matching tier still earns zero.

Upgrade preserves existing rules with automatic bonus disabled, including the
Production rules whose tier percentages already include the bonus. Enabling
automatic bonus requires base-rate tiers; explicit tiers starting at 135% or
above are rejected to prevent adding a second bonus. Existing posted commission
snapshots are never recalculated by this setting or the upgrade. This continues
the invoice-time snapshot policy, rather than retrospectively repricing all
commissions when final period achievement changes.
# Ledger review and monthly management (17.0.7.0.0)

The ledger includes linked sales orders, team leader grouping, invoice-line discount,
agency deduction and the personal-sales eligibility snapshot. The administrator's
user checkbox excludes only that person's own invoice commissions; rows remain
visible with zero commission and an explanatory note. Existing posted snapshots
retain their amounts. Bulk booking uses the same Finance + Commission Administrator
permissions, company/scope checks and invoice locks as individual booking.

Extern orders allocate their fixed agency commission proportionally over invoiced
untaxed lines (including partial invoices), deducting it from the salesperson's
commission base. A separate agency ledger liability appears only after invoice
posting. Monthly booking uses the dedicated agency journal and the agency
salesperson as partner. Credit notes retain the original commission deduction.

Rules default to the existing individual-invoice method. The optional Monthly
management basis uses Team Leader / Commission Manager roots and descendants.
After month end, one row per manager/company/month records the team's target,
posted net sales and achievement. Parent targets are counted once, custom and
longer targets are apportioned by covered days, and approved excess discounts
increase the target. Commission = target value × the configured management tier
rate; it is not calculated on invoice amounts. Management uses its own achievement
tiers without product categories. Existing rules are never converted automatically.
The close-month cron and historical calculation wizard are idempotent; earned
monthly snapshots are retained, while unbooked review rows can be retried.

The dashboard shows assigned rules/tiers and the period target, with a red notice
that commission is estimated pending Finance review and approval.

Finance can explicitly recalculate selected unbooked invoice commissions after rule or eligibility changes. The action rejects booked liabilities and invoices with calculated credit-note dependencies; it never posts a journal itself. Historical agency entries needing a changed personal base are held for review.
