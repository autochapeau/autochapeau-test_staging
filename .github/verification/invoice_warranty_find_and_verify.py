from hashlib import sha256
from io import BytesIO
from os import environ
import json

from odoo.tools.pdf import PdfFileReader

ORDER = "S68460"
REFERENCE_PAGES = (
    "bafa598bdae93ca82ed5a8d8187d17c553bda66df7161163e83176317f1105df",
    "5b0ab52a07da1c3f1112ba02d5be030f8f04fdf6b9dde9c660d1ac4ed4a0aa69",
)
assert env.cr.dbname == "autochapeau_prod_test"
module = env["ir.module.module"].search([
    ("name", "=", "account_invoice_sale_warranty"),
], limit=1)
assert module.state == "installed"
print("TEST_INVOICE_WARRANTY_MODULE_INSTALLED=true", flush=True)

from base64 import b64decode
from odoo.osv import expression

order_model = env["sale.order"].with_context(active_test=False)
move_model = env["account.move"].with_context(active_test=False)
order_domain = [("name", "ilike", "68460")]
orders = order_model.search(order_domain, limit=30)
origins = move_model.search([
    ("move_type", "=", "out_invoice"),
    ("invoice_origin", "ilike", "68460"),
], limit=30)
print("TEST_INVOICE_WARRANTY_ORDER_SEARCH " + json.dumps({
    "orders": [order.name for order in orders],
    "invoices": [
        {"invoice": move.name, "origin": move.invoice_origin, "state": move.state}
        for move in origins
    ],
}), flush=True)

def normal_number(value):
    return "".join(c for c in value.upper() if c.isalnum())

target_orders = orders.filtered(lambda order: normal_number(order.name) == ORDER)
if origins:
    target_orders |= origins.invoice_line_ids.sale_line_ids.order_id.filtered(
        lambda order: normal_number(order.name) == ORDER
    )
candidates = (target_orders.invoice_ids | origins).filtered(
    lambda move: move.move_type == "out_invoice" and move.state == "posted"
    and not move._is_downpayment()
)

def footer_expected(footer):
    source = PdfFileReader(BytesIO(b64decode(footer)), strict=False)
    if source.getNumPages() != 2:
        return None
    fingerprints = tuple(page_digest(source.getPage(index)) for index in range(2))
    return source, fingerprints

def page_digest(page):
    contents = page.getContents()
    if not contents:
        return None
    streams = contents if isinstance(contents, list) else [contents]
    return sha256(b"\n".join(stream.getObject().getData() for stream in streams)).hexdigest()

def inspect_invoice(move):
    report = env["ir.actions.report"].with_company(move.company_id)
    footers = report._get_sale_warranty_footers(move)
    if len(footers) != 1:
        return None
    expected = footer_expected(footers[0])
    if expected:
        return report, expected
    return None

sample = False
if candidates:
    targets = candidates
    print("TEST_INVOICE_WARRANTY_TARGET_FOUND=true", flush=True)
else:
    print("TEST_INVOICE_WARRANTY_TARGET_FOUND=false", flush=True)
    latest = order_model.search([("name", "=like", "S%")], order="date_order desc, id desc", limit=1)
    companies = env["res.company"].sudo().search([]).filtered("sale_footer")
    templates = env["sale.order.template"].sudo().search([]).filtered("sale_footer")
    print("TEST_INVOICE_WARRANTY_TEST_COVERAGE " + json.dumps({
        "latest_sales_order": latest.name,
        "latest_sales_order_date": str(latest.date_order),
        "companies_with_footer": len(companies),
        "templates_with_footer": len(templates),
    }), flush=True)
    footer_order_domain = expression.OR([
        [("company_id", "in", companies.ids)],
        [("sale_order_template_id", "in", templates.ids)],
    ])
    targets = move_model.browse()
    for order in order_model.search(
        expression.AND([[("invoice_status", "=", "invoiced")], footer_order_domain]),
        order="date_order desc, id desc", limit=75
    ):
        targets = order.invoice_ids.filtered(
            lambda move: move.move_type == "out_invoice" and move.state == "posted"
            and not move._is_downpayment()
        ).filtered(lambda move: bool(inspect_invoice(move)))[:1]
        if targets:
            sample = True
            break

env["ir.config_parameter"].set_param("report.url", "http://127.0.0.1:8069")
for move in targets:
    setup = inspect_invoice(move)
    assert setup, f"Could not resolve the two-page sales warranty for invoice {move.name}"
    report, (source, expected) = setup
    content, kind = report._render_qweb_pdf("account.account_invoices", res_ids=move.ids)
    assert kind == "pdf"
    result = PdfFileReader(BytesIO(content), strict=False)
    count = result.getNumPages()
    assert count >= 3
    assert page_digest(result.getPage(0)) not in expected
    for index in range(2):
        page = result.getPage(count - 2 + index)
        assert page_digest(page) == expected[index], f"Warranty page {index + 1} differs"
        assert tuple(page.mediaBox) == tuple(source.getPage(index).mediaBox)
    print("TEST_INVOICE_WARRANTY_PDF_OK " + json.dumps({
        "order": move.invoice_origin, "invoice": move.name, "invoice_pages": count - 2,
        "warranty_pages": 2, "total_pages": count, "alternative": sample,
        "matches_attached_order_pdf": expected == REFERENCE_PAGES,
    }), flush=True)

if not targets:
    print("TEST_INVOICE_WARRANTY_PDF_UNAVAILABLE=no_invoice_with_two_page_warranty", flush=True)
env.cr.rollback()
