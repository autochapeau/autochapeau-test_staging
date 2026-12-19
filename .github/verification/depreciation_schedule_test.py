from collections import Counter
from io import BytesIO
from os import environ
from zipfile import ZipFile

from odoo import Command, fields

assert env.cr.dbname == "autochapeau_prod_test"
addon = env["ir.module.module"].search([("name", "=", "account_depreciation_schedule")])
assert addon.state == "installed"
menu = env.ref("account_depreciation_schedule.menu_depreciation_schedule")
assert menu.action.res_model == "account.depreciation.schedule"

today = fields.Date.today()
Asset = env["account.asset"]
domain = [("state", "in", ("open", "close")), ("date_start", "<=", today)]
assets = Asset.search(domain)
assert assets, "No confirmed fixed assets found on TEST"

# Pick an actual asset account with a small population so the PDF smoke stays short.
sizes = Counter(
    (asset.company_id.id, asset.profile_id.account_asset_id.id)
    for asset in assets
)
company_id, account_id = min(sizes, key=sizes.get)
asset = assets.filtered_domain([
    ("company_id", "=", company_id),
    ("profile_id.account_asset_id", "=", account_id),
])[:1]
company = asset.company_id
wizard = env["account.depreciation.schedule"].with_context(
    allowed_company_ids=[company.id]
).with_company(company).create({
    "company_id": company.id,
    "date_from": today.replace(day=1),
    "date_to": today,
    "account_ids": [Command.set([account_id])],
})

schedule = wizard._get_schedule()
rows = [row for section in schedule["sections"] for row in section["rows"]]
assert asset.id in {row["asset"].id for row in rows}
currency = company.currency_id
for row in rows:
    a, b, c, d, e, f, g, h, i = row["amounts"]
    assert currency.compare_amounts(a + b + c, d) == 0
    assert currency.compare_amounts(e + f + g, h) == 0
    assert currency.compare_amounts(d - h, i) == 0
for index, total in enumerate(schedule["totals"]):
    assert currency.compare_amounts(sum(row["amounts"][index] for row in rows), total) == 0

report = wizard.env["ir.actions.report"]
preview = wizard.action_preview()
assert preview["report_type"] == "qweb-html"
html, _ = report._render_qweb_html(preview["report_name"], wizard.ids)
assert b"Depreciation Schedule" in html and b"Accumulated Depreciation" in html
assert f"model=account.asset".encode() in html

export = wizard.action_xlsx()
assert export["report_type"] == "xlsx"
xlsx, _ = report._render_xlsx(export["report_name"], wizard.ids, {})
with ZipFile(BytesIO(xlsx)) as workbook:
    assert workbook.testzip() is None
    assert b"Closing" in workbook.read("xl/sharedStrings.xml")
    assert workbook.read("xl/worksheets/sheet1.xml").count(b"<row ") >= len(rows) + 7
print(f"TEST_DEPRECIATION_SCHEDULE_HTML_XLSX_OK=true assets={len(rows)}", flush=True)

if environ.get("VERIFY_DEPRECIATION_PDF") == "1":
    wizard.env["ir.config_parameter"].set_param("report.url", "http://127.0.0.1:8069")
    assert wizard.action_pdf()["report_type"] == "qweb-pdf"
    pdf, kind = report._render_qweb_pdf(
        "account_depreciation_schedule.action_schedule_pdf", wizard.ids
    )
    assert kind == "pdf" and pdf.startswith(b"%PDF-") and len(pdf) > 1024
    print("TEST_DEPRECIATION_SCHEDULE_PDF_OK=true", flush=True)

env.cr.rollback()
