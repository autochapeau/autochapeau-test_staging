from io import BytesIO
from os import environ
import json

from odoo.tools.pdf import PdfFileReader

ORDER = "S68460"
assert env.cr.dbname == "autochapeau_prod_test"
module = env["ir.module.module"].search([
    ("name", "=", "account_invoice_sale_warranty"),
], limit=1)
assert module.state == "installed"
print("TEST_INVOICE_WARRANTY_MODULE_INSTALLED=true", flush=True)

if environ.get("VERIFY_INVOICE_WARRANTY_PDF") == "1":
    orders = env["sale.order"].search([("name", "=", ORDER)])
    assert len(orders) == 1, f"Expected one order {ORDER}, found {len(orders)}"
    order = orders
    invoices = order.invoice_ids
    candidates = invoices.filtered(
        lambda invoice: invoice.state == "posted"
        and invoice.move_type == "out_invoice"
        and not invoice._is_downpayment()
    )
    print("TEST_INVOICE_WARRANTY_LINKS " + json.dumps([
        {"invoice": move.name, "state": move.state, "type": move.move_type,
         "advance_only": bool(move._is_downpayment())}
        for move in invoices
    ]), flush=True)
    if not candidates:
        exact_origin = env["account.move"].search([
            ("company_id", "=", order.company_id.id),
            ("move_type", "=", "out_invoice"),
            ("invoice_origin", "=", ORDER),
        ])
        print("TEST_INVOICE_WARRANTY_ORIGIN_ONLY " + json.dumps([
            {"invoice": move.name, "state": move.state} for move in exact_origin
        ]), flush=True)
    assert candidates, f"No posted customer invoice linked to {ORDER}"

    def normalized_text(page):
        return " ".join(page.extract_text().split())

    def dimensions(page):
        return tuple(page.mediaBox)

    from base64 import b64decode

    order_footer = order.sale_order_template_id.sale_footer or order.company_id.sale_footer
    assert order_footer, f"No sales PDF footer configured for {ORDER}"
    source = PdfFileReader(BytesIO(b64decode(order_footer)), strict=False)
    assert source.getNumPages() == 2, "The order footer must contain exactly two warranty pages"
    expected = [normalized_text(source.getPage(i)) for i in range(2)]
    assert "Warranty Summary" in expected[0], "The first footer page is not the warranty summary"
    assert "Full Warranty Policy" in expected[1], "The second footer page is not the warranty continuation"

    env["ir.config_parameter"].set_param("report.url", "http://127.0.0.1:8069")
    for move in candidates:
        report = env["ir.actions.report"].with_company(move.company_id)
        content, kind = report._render_qweb_pdf("account.account_invoices", res_ids=move.ids)
        assert kind == "pdf"
        result = PdfFileReader(BytesIO(content), strict=False)
        count = result.getNumPages()
        assert count >= 3, f"Expected invoice pages plus two warranty pages, found {count} pages"
        assert "Warranty Summary" not in normalized_text(result.getPage(0)), "First page is not the invoice"
        for index in range(2):
            page = result.getPage(count - 2 + index)
            assert normalized_text(page) == expected[index], f"Warranty page {index + 1} differs from the order"
            assert dimensions(page) == dimensions(source.getPage(index))
        print("TEST_INVOICE_WARRANTY_PDF_OK " + json.dumps({
            "order": ORDER, "invoice": move.name, "invoice_pages": count - 2,
            "warranty_pages": 2, "total_pages": count,
        }), flush=True)
    env.cr.rollback()
