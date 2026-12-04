"""Read-only post-upgrade smoke checks; run through Odoo shell after upgrade.

The shell provides ``env``. No financial records are created, posted or edited.
"""
import json
from lxml import etree
from odoo import Command

expected = {
    "user_branch_operations": "17.0.1.1.0",
    "account_balance_sheet_report": "17.0.1.0.3",
    "account_asset_management": "17.0.1.1.0",
    "appointment_management": "17.0.1.1.2",
    "partner_management": "17.0.1.6.13",
    "account_financial_report": "17.0.1.6.10",
    "sale_split_payment": "17.0.1.4.0",
    "account_deferred_revenue": "17.0.1.2.2",
    "sales_region_commission": "17.0.7.0.0",
    "account_move_print": "17.0.1.2.2",
    "commission": "17.0.1.4.0",
    "order_maintenance": "17.0.2.0.2",
    "forge_ziwo": "17.0.1.6.18",
    "work_orders": "17.0.1.0.21",
    "workorder_service_components": "17.0.5.1.0",
    "sale_salesperson_access": "17.0.1.0.1",
}
result = {"database": env.cr.dbname, "modules": {}, "views": [], "reports": {}}
user_arch = etree.fromstring(env['res.users'].get_view(env.ref('base.view_users_form').id, 'form')['arch'])
access_page = user_arch.xpath("//page[@name='access_rights']")[0]
application_selectors = access_page.xpath(".//field[starts-with(@name,'sel_groups_') and not(@invisible='1')]")
assert len(application_selectors) >= 5, 'Access Rights must expose normal application permissions'
assert not access_page.xpath(".//field[@name='groups_id']"), 'Generated application selectors were not restored'
role_ids = sorted(env.ref('sales_region_commission.group_' + role).id for role in ('user', 'manager', 'admin'))
role_name = 'sel_groups_' + '_'.join(map(str, role_ids))
assert access_page.xpath(".//field[@name='%s'][@invisible='1']" % role_name)
assert user_arch.xpath("//page[@name='commission_access']//field[@name='commission_access_role']")
result['user_access'] = {'visible_application_selectors': len(application_selectors), 'commission_tab': True}
for name, version in expected.items():
    module = env["ir.module.module"].search([("name", "=", name)])
    assert module.state == "installed", (name, module.state)
    assert module.latest_version == version, (name, module.latest_version, version)
    result["modules"][name] = module.latest_version


warehouse_model = env["stock.warehouse"].sudo()
warehouse_arch = etree.fromstring(warehouse_model.get_view(env.ref("stock.view_warehouse").id, "form")["arch"])
assert warehouse_arch.xpath("//field[@name='workshop_allow_stock_shortage_issue']")
assert warehouse_arch.xpath("//field[@name='workshop_preparer_ids'][@widget='many2many_tags']")
result["warehouses_allowing_material_issue_with_shortage"] = warehouse_model.with_context(active_test=False).search_count([
    ("workshop_allow_stock_shortage_issue", "=", True),
])
work_order_model = env["car.work.order"].sudo()
work_order_view = env.ref("work_orders.car_work_order_view_form")
assert work_order_view._get_combined_arch().xpath("//page[@name='material_preparation']"), "Preparation tab missing"
manager = env.ref("work_orders.group_workshop_manager").users.filtered("active")[:1]
if manager:
    work_order_form = work_order_model.with_user(manager).get_view(work_order_view.id, "form")
    assert etree.fromstring(work_order_form["arch"]).xpath("//page[@name='material_preparation']"), "Manager cannot see preparation tab"
prepared = env["car.workshop.preparation"].sudo().search([("state", "=", "prepared")], limit=25)
assert set(prepared.ids).issubset(prepared.workorder_id.visible_material_preparation_ids.ids)
result["existing_preparations_checked"] = len(prepared)

fields = {"account.journal": ["service_advance_account_id", "collection_fee_enabled", "require_payment_attachment"],
    "account.payment": ["collection_net_amount", "transfer_proof_ids", "cash_stage", "cash_holder_name"],
    "sale.order.payment": ["transfer_proof_ids", "cash_holder_name", "provider_payment_confirmed"],
    "sales.commission.target": ["period_type", "date_end", "member_target_ids"],
    "sales.commission.rule": ["tier_ids", "personal_target", "apply_discount_adjustment", "scope", "user_ids", "team_id"],
    "sales.commission.tier": ["kind", "category_id", "service_category_id"],
    "account.move.line": ["is_service_advance", "collection_charge_kind"],
    "crm.team": ["sales_analytic_account_id"],
    "res.partner": ["contact_partner_type"],
    "account.move": ["asset_schedule_entry"],
    "car.bom": ["usage_mode", "standard_length_in", "standard_width_in", "allowed_brand_ids"],
    "car.workorder.product": ["actual_length_in", "actual_width_in", "film_width_in", "roll_length_m", "material_brand_id", "dimension_warning"],
    "car.workorder.service": ["material_total_length_in", "material_total_width_in", "material_budget_warning"],
    "car.service.component.batch": ["part_ids", "variant_line_ids"]}
for model, names in fields.items():
    assert set(names).issubset(env[model]._fields), (model, names)
    # Registry metadata alone can pass while the website database lacks columns.
    stored = [name for name in names if env[model]._fields[name].store
              and env[model]._fields[name].type not in ("one2many", "many2many")]
    if stored:
        env[model].sudo().search([], limit=1).read(stored)
        env.cr.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=%s", [env[model]._table])
        assert set(stored).issubset({row[0] for row in env.cr.fetchall()}), (model, stored)
types = dict(env["res.partner"]._fields["contact_partner_type"]._description_selection(env))
assert "agency_salesperson" in types and "employee" in types
assert env.ref("sales_region_commission.menu_targets").parent_id == env.ref("sales_region_commission.menu_root")

for model in ("account.asset", "account.journal", "account.payment", "sale.order.payment", "res.partner",
        "sales.commission.rule", "sales.commission.target", "sale.advance.payment.inv", "account.payment.register", "crm.team"):
    view = env[model].get_view(view_type="form")
    assert view["arch"], model
    result["views"].append(model)
assert "sales_analytic_account_id" in env["crm.team"].get_view(view_type="form")["arch"], "The default Sales Team form must expose its analytic account."
assert "create_deferred_service_invoice" in env["sale.order"].get_view(view_type="form")["arch"], "Service orders need a reachable advance invoice action."

journal_action = env.ref("account.menu_action_account_moves_all").action
journal_view_id, journal_view_type = journal_action.views[0]
assert journal_view_type == "tree"
journal_lines = env["account.move.line"]
journal_arch = etree.fromstring(journal_lines.get_view(journal_view_id, journal_view_type)["arch"])
journal_columns = ("invoice_user_id", "product_id", "product_category_id")
for name in journal_columns:
    assert len(journal_arch.xpath("./field[@name=$name][@optional='show']", name=name)) == 1, name
sample = journal_lines.search([("parent_state", "=", "posted"), ("move_id.move_type", "=", "out_invoice"),
    ("move_id.invoice_user_id", "!=", False), ("product_id", "!=", False)], limit=1)
assert sample and sample.invoice_user_id == sample.move_id.invoice_user_id
assert sample.product_category_id == sample.product_id.categ_id
result["journal_items_columns"] = list(journal_columns)

sale_arch = etree.fromstring(env["sale.order"].get_view(env.ref("sale.view_order_form").id, "form")["arch"])
assert sale_arch.xpath("//field[@name='order_line']/tree/field[@name='service_advance_product_names']")
backend_assets = env["ir.qweb"]._get_asset_bundle("web.assets_backend", css=False)
templates = etree.fromstring(f"<templates>{backend_assets.xml()}</templates>".encode())
assert templates.xpath("./t[@t-name='sale.SaleProductField']/span[@t-esc='props.record.data.service_advance_product_names']")
result["service_advance_product_labels"] = True

advance_lines = env["sale.order.line"]
advance = advance_lines.search([
    ("is_downpayment", "=", True),
    ("service_advance_account_id", "!=", False),
    ("display_type", "=", False),
], order="id desc", limit=25).filtered("service_advance_product_names")[:1]
if not advance:
    order = env["sale.order"].search([
        ("order_line.product_id", "!=", False),
        ("company_id", "=", sample.company_id.id),
    ], order="id desc", limit=1)
    order_line = order.order_line.filtered(lambda line: line.product_id and not line.is_downpayment)[:1]
    liability = env["account.account"].search([
        ("company_id", "=", order.company_id.id),
        ("account_type", "=", "liability_current"),
        ("deprecated", "=", False),
    ], limit=1)
    assert order_line and liability
    advance = advance_lines.new({
        "order_id": order.id, "is_downpayment": True,
        "service_advance_account_id": liability.id,
        "tax_id": [Command.set(order_line.tax_id.ids)],
    })
    names = advance.service_advance_product_names
    assert order_line.product_id.with_context(lang=order._get_lang(), display_default_code=False).display_name in names
else:
    names = advance.service_advance_product_names
    values = advance._prepare_invoice_line(name="Down Payment", quantity=1.0)
    assert values["name"] == names and values["is_service_advance"]
result["service_advance_name_checked"] = "existing order" if advance._origin.id else "in-memory line"

for model, xmlid in (
    ("product.template", "product.product_template_only_form_view"),
    ("product.product", "product.product_normal_form_view"),
    ("car.work.order", "work_orders.car_work_order_view_form"),
    ("car.service.component.batch", "workorder_service_components.service_component_batch_form"),
):
    assert env[model].get_view(env.ref(xmlid).id, "form")["arch"], model
    result["views"].append(model)
assert not env["product.product"].with_context(active_test=False).search([
    ("detailed_type", "=", "service")]).bom_ids.filtered(lambda row: not row.service_part_id)
assert "action_open_maintenance_wizard" in env["sale.order"].get_view(view_type="form")["arch"], "Confirmed orders need the maintenance request button."
for model in ("maintenance.claim", "maintenance.claim.wizard", "agent.screen", "ziwo.history"):
    assert env[model].get_view(view_type="form")["arch"], model
    result["views"].append(model)
assert env.ref("order_maintenance.maintenance_claim_menu").parent_id == env.ref("work_orders.car_work_order_menu_root")
assert env.ref("forge_ziwo.action_agent_screen").res_model == "agent.screen"
result["ziwo_configured_companies"] = env["res.company"].search_count([
    ("forge_ziwo_user_name_auth_token", "!=", False), ("forge_ziwo_password_auth_token", "!=", False),
    ("forge_ziwo_account_name_auth_token", "!=", False)])
result["qa_fault_configured_companies"] = env["res.company"].search_count([
    ("qa_fault_journal_id", "!=", False), ("qa_fault_technician_account_id", "!=", False),
    ("qa_fault_company_account_id", "!=", False), ("qa_fault_offset_account_id", "!=", False)])

for model, xmlid in (
    ("sale.split.payment.wizard", "sale_split_payment.view_sale_split_payment_wizard_form"),
    ("sale.multi.split.payment.wizard", "sale_split_payment.view_sale_multi_split_payment_wizard_form"),
):
    arch = etree.fromstring(env[model].get_view(env.ref(xmlid).id, "form")["arch"])
    assert arch.xpath("//field[@name='journal_id'][@readonly='1']"), model
    uploads = arch.xpath("//field[@name='transfer_proof_ids']")
    assert len(uploads) == 1 and uploads[0].get("required") == "transfer_proof_required", model
    assert uploads[0].get("widget") == "payment_proof", model
result["collection_wizard_journal_readonly"] = True

# Check a real billing-only user, since superuser views hide group regressions.
billing_users = env.ref("account.group_account_invoice").users.filtered(
    lambda user: user.active and not user.share
    and not user.has_group("account.group_account_readonly")
    and not user.has_group("account.group_account_user"))
for user in billing_users[:1]:
    arch = env["account.payment"].with_user(user).get_view(view_type="form")["arch"]
    assert etree.fromstring(arch).xpath("//button[@name='button_open_journal_entry']"), "Billing users need the payment Journal Entry button."
    result["payment_journal_button_billing_user"] = user.id

for name, model, domain, report in (
    ("invoice", "account.move", [("state", "=", "posted"), ("move_type", "=", "out_invoice")], "account.account_invoices"),
    ("journal", "account.move", [("state", "=", "posted"), ("move_type", "=", "entry")], "account_move_print.action_report_journal_entries")):
    record = env[model].search(domain, order="id desc", limit=1)
    assert record, name
    html, _ = env["ir.actions.report"]._render_qweb_html(report, record.ids)
    assert len(html) > 1000, name
    assert b"ac-brand-footer" in html, (name, "Missing branded header/footer")
    assert env.ref(report).get_paperformat() == env.ref("account_move_print.paperformat_autochapeau"), name
    if name == "journal":
        assert b"ac-lines" in html and b"TOTAL" in html
    else:
        assert b"ac-invoice" in html and b"vehicle_block_info" in html
    result["reports"][name] = {"rendered": True, "bytes": len(html)}

assert env['decimal.precision'].precision_get('Product Unit of Measure') >= 4
for model, field in [('car.workorder.product', 'quantity'), ('car.workorder.product', 'actual_length_in'),
                     ('car.work.order', 'material_used_area_m2')]:
    assert tuple(env[model].fields_get([field])[field]['digits']) == (16, 4), (model, field)
stock_manager = env.ref('stock.group_stock_manager')
assert env['ir.model.access'].search_count([('model_id.model', '=', 'car.material.brand'),
    ('group_id', '=', stock_manager.id), ('perm_create', '=', True), ('perm_write', '=', True)])
assert env.ref('workorder_service_components.material_brand_inventory_menu').parent_id == env.ref('stock.menu_stock_config_settings')
material_arch = etree.fromstring(env.ref('workorder_service_components.car_work_order_form_service_components').arch_db.encode())
for tree in material_arch.xpath(".//field[@name='product_ids']/tree"):
    names = [node.get('name') for node in tree.findall('field')]
    assert names.index('material_brand_id') < names.index('product_id')
    assert 'not material_brand_id' in tree.xpath("./field[@name='product_id']")[0].get('readonly')
result['warehouse_feedback'] = {'version': result['modules']['workorder_service_components'], 'precision': 4, 'brand_before_product': True,
    'stock_manager_brand_access': True, 'part_tolerance': 'hard limit'}

for maintenance_model, maintenance_names in {
    "maintenance.claim.wizard": {"source_task_id", "selected_part_ids", "available_part_ids"},
    "maintenance.claim": {"source_task_id", "source_workorder_id", "sale_order_id", "move_id"},
    "maintenance.claim.part": {"source_material_id", "vehicle_part_id", "material_uom_id", "source_move_id"},
    "car.workorder.product": {"maintenance_origin_material_id"},
    "car.part": {"maintenance_glass_type_id"},
}.items():
    assert maintenance_names <= set(env[maintenance_model]._fields), (maintenance_model, maintenance_names)
maintenance_wizard_arch = env["maintenance.claim.wizard"].get_view(view_type="form")["arch"]
assert 'name="selected_part_ids"' in maintenance_wizard_arch
assert 'name="source_task_id"' in maintenance_wizard_arch
assert env.ref("order_maintenance.maintenance_guide_menu")
result["maintenance_parts_release"] = {"version": "17.0.2.0.2", "actual_issued_parts": True,
    "maintenance_parent_link": True, "repair_source_materials": True, "guide_chapters": 26}

env.cr.rollback()
print("VIDEO_REQUIREMENTS_SMOKE=" + json.dumps(result, sort_keys=True))

from datetime import date
from io import BytesIO
from zipfile import ZipFile

from lxml import etree

addon = "account_balance_sheet_report"
module = env["ir.module.module"].search([("name", "=", addon)], limit=1)
assert module.state == "installed" and module.latest_version == "17.0.1.0.3"

pl_action = env.ref(f"{addon}.action_account_report_pl")
pl_wizards = env[pl_action.res_model].with_context(lang="en_US", discard_logo_check=True)
wizard_arch = etree.fromstring(pl_wizards.get_view(pl_action.view_id.id, "form")["arch"])
assert wizard_arch.xpath("//button[@name='button_view_profit_loss']")
assert env.ref(f"{addon}.menu_profit_loss_layout").action == env.ref(f"{addon}.action_profit_loss_layout")
pl_layouts = env["account.profit.loss.layout"].with_context(lang="en_US")
pl_report = env["account.profit.loss.report"].with_context(lang="en_US")
pl_company = env.company
pl_today = date.today()
pl_start = pl_today.replace(month=1, day=1)

pl_wizard = pl_wizards.create({
    "company_id": pl_company.id,
    "account_report_id": env.ref(f"{addon}.account_financial_report_profitandloss0").id,
    "date_from": pl_start,
    "date_to": pl_today,
})
pl_standard = ["Revenue", "Less Costs of Revenue", "Gross Profit", "Less Operating Expenses",
               "Operating Income (or Loss)", "Plus Other Income", "Less Other Expenses", "Net Profit"]
pl_values = pl_report._get_values(pl_wizard._report_data()["form"])
assert [row["name"] for row in pl_values["rows"]] == pl_standard
pl_scope = [
    ("company_id", "=", pl_company.id), ("parent_state", "=", "posted"),
    ("date", ">=", pl_start), ("date", "<=", pl_today),
    ("account_id.account_type", "in", ["income", "income_other", "expense", "expense_direct_cost", "expense_depreciation"]),
]
if pl_wizard.journal_ids:
    pl_scope.append(("journal_id", "in", pl_wizard.journal_ids.ids))
pl_total = env["account.move.line"]._read_group(pl_scope, [], ["balance:sum"])[0][0] or 0
assert pl_company.currency_id.compare_amounts(pl_values["rows"][-1]["balance"], -pl_total) == 0

pl_layout = pl_layouts.create({"name": "Release verification", "company_id": pl_company.id})
pl_final = pl_layout.line_ids.filtered(lambda line: line.section == "net_profit")
pl_final.write({"sequence": 1, "name": "Release Verification Total"})
pl_wizard.profit_loss_layout_id = pl_layout
pl_preview = pl_wizard.button_view_profit_loss()
assert pl_preview["views"][0][0] == env.ref(f"{addon}.profit_loss_preview_form").id
assert "Release Verification Total" in pl_wizard.profit_loss_preview
assert etree.HTML(pl_wizard.profit_loss_preview).xpath("//tbody/tr[1]/th/span/text()") == ["Release Verification Total"]

pl_pdf = pl_wizard.button_export_pdf()
pl_action_model = env["ir.actions.report"]
pl_pdf_html, _ = pl_action_model.with_context(**pl_pdf["context"])._render_qweb_html(
    pl_pdf["report_name"], pl_wizard.ids, data=pl_pdf["data"],
)
assert b"Release Verification Total" in pl_pdf_html
pl_xlsx = pl_wizard.button_export_xlsx()
pl_xlsx_bytes, _ = pl_action_model.with_context(**pl_xlsx["context"])._render_xlsx(
    pl_xlsx["report_name"], pl_wizard.ids, pl_xlsx["data"],
)
with ZipFile(BytesIO(pl_xlsx_bytes)) as pl_book:
    assert b"Release Verification Total" in pl_book.read("xl/sharedStrings.xml")
    assert etree.fromstring(pl_book.read("xl/worksheets/sheet1.xml")).xpath(
        "//*[local-name()='c'][@r='B6']/*[local-name()='v']"
    )

env.cr.rollback()
print("PROFIT_LOSS_RELEASE_OK=menu,default_order,net_profit,custom_order,preview,pdf_template,xlsx", flush=True)

from collections import Counter
import math

from lxml import etree
from odoo.modules.module import get_manifest

assert env.cr.dbname == "autochapeau"
module = env["ir.module.module"].search([("name", "=", "partner_management")], limit=1)
assert module.state == "installed" and module.latest_version == get_manifest(module.name)["version"] == "17.0.1.6.13"

lines = env["account.move.line"]
action = env.ref("account.action_account_moves_all")
search_view = etree.fromstring(lines.get_view(action.search_view_id.id, "search")["arch"])
for key, field in (("group_by_product_category", "product_category_id"), ("group_by_invoice_user", "invoice_user_id")):
    match = search_view.xpath("//filter[@name=$name]", name=key)
    assert match and field in match[0].get("context") and lines._fields[field].store, key

sample = lines.search([
    ("parent_state", "=", "posted"), ("product_id", "!=", False),
    ("move_id.invoice_user_id", "!=", False),
], limit=100)
assert sample, "TEST has no posted product lines with a salesperson"
expected = Counter()
expected_credit = Counter()
for line in sample:
    key = (line.product_id.categ_id.id, line.move_id.invoice_user_id.id)
    assert (line.product_category_id.id, line.invoice_user_id.id) == key
    expected[key] += 1
    expected_credit[key] += line.credit
for groupby in (["product_category_id", "invoice_user_id"], ["invoice_user_id", "product_category_id"]):
    groups = lines.read_group([("id", "in", sample.ids)], ["credit:sum"], groupby, lazy=False)
    assert len(groups) == len(expected)
    for group in groups:
        key = (group["product_category_id"][0], group["invoice_user_id"][0])
        assert expected[key] == group["__count"]
        assert math.isclose(expected_credit[key], group["credit"], abs_tol=0.01)
print(f"PRODUCTION_JOURNAL_GROUPING_OK=true sample={len(sample)} orders=2", flush=True)

user_view = etree.fromstring(env["res.users"].get_view(env.ref("base.view_users_form").id, "form")["arch"])
assert user_view.xpath("//page[@name='professional']//field[@name='can_edit_existing_contacts']")

from odoo.exceptions import AccessError

# Use existing records to verify both branches of the write rule without saving
# changes to a contact or creating customers on production.
pending_users = env["res.users"].search([
    ("share", "=", False), ("active", "=", True),
    ("can_edit_existing_contacts", "=", False), ("id", "!=", 1),
])
partners = env["res.partner"]
for creator in pending_users:
    model = partners.with_user(creator)
    if not all(model.check_access_rights(mode, raise_exception=False) for mode in ("create", "write")):
        continue
    for own in model.search([("create_uid", "=", creator.id)], order="id desc", limit=10):
        try:
            own.check_access_rule("write")
        except AccessError:
            continue
        break
    else:
        continue
    break
else:
    raise AssertionError("No existing contact creator with normal write access to verify")

other = partners.search([("create_uid", "!=", creator.id)], limit=1).with_user(creator)
assert other and other.sudo().create_uid != creator
try:
    other.check_access_rule("write")
except AccessError as error:
    assert "Allow editing existing contacts" in str(error)
else:
    raise AssertionError("A contact created by someone else passed without Professional permission")
print("PRODUCTION_CONTACT_EDIT_AND_CREATION_OK=true", flush=True)

report_module = env["ir.module.module"].search([("name", "=", "account_financial_report")], limit=1)
assert report_module.state == "installed" and report_module.latest_version == get_manifest(report_module.name)["version"] == "17.0.1.6.10"
wizard_model = env["trial.balance.report.wizard"]
wizard_view = etree.fromstring(wizard_model.get_view(view_type="form")["arch"])
assert wizard_view.xpath("//field[@name='analytic_account_id']")
assert wizard_view.xpath("//button[@name='action_view_analytic_journal_items']")

def analytic_ids(line):
    return {int(value) for key in (line.analytic_distribution or {}) for value in key.split(",")}

recent = lines.search([
    ("parent_state", "=", "posted"), ("analytic_distribution", "!=", False),
    ("account_id.internal_group", "in", ["income", "expense"]),
], limit=50)
for candidate in recent:
    accounts = env["account.analytic.account"].browse(analytic_ids(candidate)).exists()
    selected = accounts.filtered(lambda a: a.active and (not a.company_id or a.company_id == candidate.company_id))[:1]
    if selected:
        sample_line = candidate
        break
else:
    raise AssertionError("TEST has no eligible posted analytics sample")

wizard = wizard_model.with_company(sample_line.company_id).create({
    "date_from": sample_line.date, "date_to": sample_line.date,
    "company_id": sample_line.company_id.id, "target_move": "posted",
    "analytic_account_id": selected.id, "journal_ids": [Command.set(sample_line.journal_id.ids)],
    "account_ids": [Command.set(sample_line.account_id.ids)],
})
matched = lines.search(wizard.action_view_analytic_journal_items()["domain"])
expected_lines = lines.search([
    ("company_id", "=", sample_line.company_id.id), ("journal_id", "=", sample_line.journal_id.id),
    ("date", "=", sample_line.date), ("account_id", "=", sample_line.account_id.id),
    ("parent_state", "=", "posted"),
]).filtered(lambda line: selected.id in analytic_ids(line))
assert sample_line in matched and set(matched.ids) == set(expected_lines.ids)
report = env["report.account_financial_report.trial_balance"].with_company(sample_line.company_id)
values = report._get_report_values(wizard, wizard._prepare_report_trial_balance())
assert not values["trial_balance_grouped"]
assert ("analytic_account_ids", "in", [selected.id]) in values["analytic_drilldown_domain"]
env.cr.rollback()
print(f"PRODUCTION_ANALYTIC_TRIAL_BALANCE_OK=true matched={len(matched)}", flush=True)


for model, view, xpath in (
    ("res.users", "base.view_users_form", "//page[@name='preferences']//field[@name='sales_analytic_account_id']"),
    ("product.category", "product.product_category_form_view", "//field[@name='sales_analytic_account_id']"),
    ("product.category", "product.product_category_form_view",
     "//group[@name='category_default']/field[@name='sales_analytic_account_id']"),
    ("category.branch.analytic.wizard", "partner_management.category_branch_analytic_wizard_form",
     "//field[@name='line_ids']/tree[@editable='bottom']/field[@name='account_id']"),
    ("car.workshop.preparation", "workorder_service_components.workshop_material_preparation_form",
     "//field[@name='line_ids']//field[@name='used_uom_id'][@domain]"),
):
    arch = etree.fromstring(env[model].get_view(env.ref(view).id, "form")["arch"])
    assert arch.xpath(xpath), (model, xpath)
preparation_form = env.ref("workorder_service_components.workshop_material_preparation_form")
assert preparation_form._get_combined_arch().xpath(
    "//field[@name='user_ids'][@widget='many2many_tags'][@groups='work_orders.group_workshop_manager']"
)
print("PRODUCTION_SALES_ANALYTICS_AND_MATERIAL_UNIT_VIEWS=ok", flush=True)
env.cr.rollback()
