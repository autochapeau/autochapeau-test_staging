"""Read-only post-upgrade smoke checks; run through Odoo shell on TEST only.

The shell provides ``env``. No financial records are created, posted or edited.
"""
import json
from lxml import etree
from odoo.exceptions import UserError
from odoo.modules.module import get_manifest

assert env.cr.dbname == "autochapeau_prod_test"
from odoo.addons.workorder_service_components.models.regional_stock import AUTOFLEX_WAREHOUSE_CODES

warehouse_model = env["stock.warehouse"].sudo()
regional_routing = {}
for branch_code in AUTOFLEX_WAREHOUSE_CODES:
    branches = warehouse_model.search([("code", "=", branch_code)])
    destinations = set()
    for branch in branches:
        try:
            destinations.add(branch._get_autoflex_warehouse().code)
        except UserError:
            destinations.add("missing regional warehouse")
    regional_routing[branch_code] = sorted(destinations)

category = env["product.category"].sudo().with_context(lang="en_US").search([
    ("name", "=", "Body Kits & Accessories Parts"),
])
products = env["product.product"].sudo()
accessories = products.search_count([
    ("categ_id", "child_of", category.ids), ("type", "in", ["product", "consu"]),
]) if category else 0
workshops = env["car.workshop"].sudo().search([
    "|", ("code", "=", "autoflex"), "&", ("code", "=", False), ("name", "ilike", "autoflex"),
])
services = products.search([("type", "=", "service"), ("workshop_id", "in", workshops.ids)])
print("AUTOFLEX_TEST_CONFIGURATION=" + json.dumps({
    "warehouse_routes": regional_routing,
    "accessory_products": accessories,
    "services_with_configured_components": len(services.filtered(
        lambda service: service.service_part_ids.component_ids
    )),
}, sort_keys=True), flush=True)

expected = {
    "account_asset_management": "17.0.1.1.0",
    "appointment_management": get_manifest("appointment_management")["version"],
    "partner_management": get_manifest("partner_management")["version"],
    "sale_split_payment": "17.0.1.4.0",
    "account_deferred_revenue": get_manifest("account_deferred_revenue")["version"],
    "sales_region_commission": get_manifest("sales_region_commission")["version"],
    "account_move_print": "17.0.1.2.2",
    "commission": "17.0.1.5.0",
    "work_orders": get_manifest("work_orders")["version"],
    "workorder_service_components": get_manifest("workorder_service_components")["version"],
}
result = {"database": env.cr.dbname, "modules": {}, "views": [], "reports": {}}
for name, version in expected.items():
    module = env["ir.module.module"].search([("name", "=", name)])
    assert module.state == "installed", (name, module.state)
    assert module.latest_version == version, (name, module.latest_version, version)
    result["modules"][name] = module.latest_version

fields = {"account.journal": ["service_advance_account_id", "collection_fee_enabled", "require_payment_attachment"],
    "account.payment": ["collection_net_amount", "transfer_proof_ids", "cash_stage", "cash_holder_name"],
    "sale.order.payment": ["transfer_proof_ids", "cash_holder_name", "provider_payment_confirmed"],
    "res.company": ["technician_accrual_enabled", "technician_journal_id", "technician_expense_id", "technician_payable_id"],
    "technicians.commission.settlement": ["move_id"],
    "sales.commission.target": ["period_type", "date_end", "member_target_ids"],
    "sales.commission.rule": ["tier_ids", "personal_target", "apply_discount_adjustment"],
    "account.move.line": ["is_service_advance", "collection_charge_kind"],
    "crm.team": ["sales_analytic_account_id"],
    "res.partner": ["contact_partner_type"],
    "account.move": ["asset_schedule_entry"]}
assert env.ref("commission.menu_technician_accounting").active
assert env.ref("commission.technician_accounting_settings").active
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
env.cr.rollback()
print("VIDEO_REQUIREMENTS_SMOKE=" + json.dumps(result, sort_keys=True))
