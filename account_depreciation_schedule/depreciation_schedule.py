from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools.misc import format_date


class DepreciationSchedule(models.TransientModel):
    _name = "account.depreciation.schedule"
    _description = "Depreciation Schedule"

    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company
    )
    date_from = fields.Date("Start Date", required=True)
    date_to = fields.Date("End Date", required=True)
    account_ids = fields.Many2many("account.account", string="Asset Accounts")
    include_unposted = fields.Boolean(
        "Include Unposted Depreciation",
        help="Include planned depreciation and draft disposal entries. "
        "Opening balances imported without journal entries are always included.",
    )
    include_draft_assets = fields.Boolean("Include Draft Assets")

    @api.model
    def default_get(self, field_names):
        values = super().default_get(field_names)
        company = self.env["res.company"].browse(values.get("company_id")) or self.env.company
        dates = company.compute_fiscalyear_dates(fields.Date.context_today(self))
        for name in ("date_from", "date_to"):
            if name in field_names:
                values.setdefault(name, dates[name])
        return values

    @api.onchange("company_id")
    def _onchange_company_id(self):
        self.account_ids = self.account_ids.filtered(
            lambda account: account.company_id == self.company_id
        )

    @api.constrains("date_from", "date_to")
    def _check_dates(self):
        for wizard in self:
            if wizard.date_from and wizard.date_to and wizard.date_from > wizard.date_to:
                raise ValidationError(_("The start date must be on or before the end date."))

    def action_preview(self):
        return self.env.ref(
            "account_depreciation_schedule.action_schedule_html"
        ).report_action(self, config=False)

    def action_pdf(self):
        return self.env.ref(
            "account_depreciation_schedule.action_schedule_pdf"
        ).report_action(self, config=False)

    def action_xlsx(self):
        return self.env.ref(
            "account_depreciation_schedule.action_schedule_xlsx"
        ).report_action(self, config=False)

    def _get_schedule(self):
        self.ensure_one()
        self.check_access_rights("read")
        self.check_access_rule("read")
        if self.company_id not in self.env.companies:
            raise AccessError(_("Select a company that is active in your accounting session."))
        self._check_dates()
        asset_domain = [
            ("company_id", "=", self.company_id.id),
            ("date_start", "<=", self.date_to),
        ]
        if self.account_ids:
            asset_domain.append(("profile_id.account_asset_id", "in", self.account_ids.ids))
        if not self.include_draft_assets:
            asset_domain.append(("state", "!=", "draft"))

        assets = self.env["account.asset"].with_context(active_test=False).search(
            asset_domain, order="date_start, code, id"
        )
        lines = self.env["account.asset.line"].search([
            ("asset_id", "in", assets.ids),
            ("type", "in", ("depreciate", "remove")),
        ], order="line_date, id")
        lines_by_asset = defaultdict(list)
        for line in lines:
            lines_by_asset[line.asset_id.id].append(line)

        groups = defaultdict(list)
        method_labels = dict(self.env["account.asset.profile"]._selection_method())
        currency = self.company_id.currency_id
        for asset in assets:
            row = self._asset_row(asset, lines_by_asset[asset.id], currency, method_labels)
            if row:
                groups[asset.profile_id.account_asset_id].append(row)

        sections = [
            {
                "name": account.display_name,
                "rows": rows,
                "totals": self._sum_amounts(rows, currency),
            }
            for account, rows in sorted(groups.items(), key=lambda item: (item[0].code, item[0].id))
        ]
        return {
            "sections": sections,
            "totals": self._sum_amounts(
                [row for section in sections for row in section["rows"]], currency
            ),
            "characteristics": [_("Acquired"), _("First Depreciation"), _("Method"), _("Rate")],
            "columns": [
                (_("Asset Cost"), [_("Opening"), _("Additions"), _("Disposals"), _("Closing")]),
                (_("Accumulated Depreciation"), [
                    _("Opening"), _("Period Depreciation"), _("On Disposals"), _("Closing"),
                ]),
                (_("Net Book Value"), [_("Closing")]),
            ],
            "entry_scope": (
                _("Posted and unposted depreciation")
                if self.include_unposted
                else _("Posted depreciation and imported balances")
            ),
        }

    def _asset_row(self, asset, lines, currency, method_labels):
        opening_depr = period_depr = 0.0
        first_depr = disposal = False
        for line in lines:
            move = line.move_id
            if move and move.state == "cancel":
                continue
            if line.type == "depreciate" and not first_depr:
                first_depr = line.line_date
            if not (line.init_entry or move.state == "posted" or self.include_unposted):
                continue
            # A forced posting date controls the ledger period. Imported lines have no move.
            effective_date = move.date or line.line_date
            if effective_date > self.date_to:
                continue
            if line.type == "remove":
                disposal = effective_date
            elif effective_date < self.date_from:
                opening_depr += line.amount
            else:
                period_depr += line.amount

        if disposal and disposal < self.date_from:
            return None
        cost = currency.round(asset.purchase_value)
        opening_cost = cost if asset.date_start < self.date_from else 0.0
        additions = cost - opening_cost
        removed_cost = -cost if disposal else 0.0
        closing_cost = currency.round(opening_cost + additions + removed_cost)
        opening_depr = currency.round(opening_depr)
        period_depr = currency.round(period_depr)
        removed_depr = -currency.round(opening_depr + period_depr) if disposal else 0.0
        closing_depr = currency.round(opening_depr + period_depr + removed_depr)
        closing_book = currency.round(closing_cost - closing_depr)

        rate = None
        if asset.method in ("degressive", "degr-linear", "degr-limit"):
            rate = asset.method_progress_factor
        elif asset.method_number:
            years = asset.method_number
            if asset.method_time == "number":
                years *= {"month": 1, "quarter": 3, "year": 12}[asset.method_period] / 12
            rate = 1 / years
        return {
            "asset": asset,
            "first_depr": first_depr,
            "method": method_labels[asset.method],
            "rate": rate,
            "amounts": (
                opening_cost, additions, removed_cost, closing_cost,
                opening_depr, period_depr, removed_depr, closing_depr, closing_book,
            ),
        }

    @staticmethod
    def _sum_amounts(rows, currency):
        return tuple(
            currency.round(sum(row["amounts"][index] for row in rows))
            for index in range(9)
        )


class DepreciationScheduleReport(models.AbstractModel):
    _name = "report.account_depreciation_schedule.schedule_document"
    _description = "Depreciation Schedule preview and PDF"

    @api.model
    def _get_report_values(self, docids, data=None):
        wizard = self.env["account.depreciation.schedule"].browse(docids)
        return {"wizard": wizard, "schedule": wizard._get_schedule()}


class DepreciationScheduleXlsx(models.AbstractModel):
    _name = "report.account_depreciation_schedule.schedule_xlsx"
    _inherit = "report.report_xlsx.abstract"
    _description = "Depreciation Schedule XLSX"

    def generate_xlsx_report(self, workbook, data, wizard):
        schedule = wizard._get_schedule()
        sheet = workbook.add_worksheet("Depreciation Schedule")
        title = workbook.add_format({"bold": True, "font_size": 16})
        header = workbook.add_format({"bold": True, "bg_color": "#E5EEF3", "text_wrap": True})
        group = workbook.add_format({"bold": True, "bg_color": "#E5EEF3"})
        date_style = workbook.add_format({"num_format": "yyyy-mm-dd"})
        percent = workbook.add_format({"num_format": "0.00%"})
        decimal_places = wizard.company_id.currency_id.decimal_places
        amount_pattern = "#,##0" + ("." + "0" * decimal_places if decimal_places else "")
        number = workbook.add_format({"num_format": amount_pattern})
        group_amount = workbook.add_format({
            "num_format": amount_pattern, "bold": True, "bg_color": "#E5EEF3",
        })
        sheet.merge_range("A1:N1", _("Depreciation Schedule"), title)
        sheet.merge_range("A2:N2", wizard.company_id.display_name)
        sheet.merge_range("A3:N3", "{} – {} • {} • {}".format(
            format_date(self.env, wizard.date_from),
            format_date(self.env, wizard.date_to),
            wizard.company_id.currency_id.name,
            schedule["entry_scope"],
        ))
        sheet.set_column("A:A", 44)
        sheet.set_column("B:C", 15)
        sheet.set_column("D:D", 25)
        sheet.set_column("E:E", 12)
        sheet.set_column("F:N", 17)
        sheet.freeze_panes(6, 1)

        column = 5
        for label, headings in schedule["columns"]:
            last_column = column + len(headings) - 1
            if column == last_column:
                sheet.write_string(4, column, label, header)
            else:
                sheet.merge_range(4, column, 4, last_column, label, header)
            column = last_column + 1
        headings = [_("Asset Account / Asset"), *schedule["characteristics"]]
        headings.extend(label for _, labels in schedule["columns"] for label in labels)
        sheet.write_row(5, 0, headings, header)
        sheet.set_row(5, 28)

        row_number = 6
        for section in schedule["sections"]:
            sheet.write_string(row_number, 0, section["name"], group)
            sheet.write_row(row_number, 5, section["totals"], group_amount)
            row_number += 1
            for row in section["rows"]:
                asset = row["asset"]
                sheet.write_string(row_number, 0, asset.display_name)
                sheet.write_datetime(row_number, 1, asset.date_start, date_style)
                if row["first_depr"]:
                    sheet.write_datetime(row_number, 2, row["first_depr"], date_style)
                sheet.write_string(row_number, 3, row["method"])
                if row["rate"] is not None:
                    sheet.write_number(row_number, 4, row["rate"], percent)
                sheet.write_row(row_number, 5, row["amounts"], number)
                row_number += 1
        sheet.write_string(row_number, 0, _("Total"), group)
        sheet.write_row(row_number, 5, schedule["totals"], group_amount)
