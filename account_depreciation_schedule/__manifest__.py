{
    "name": "Depreciation Schedule",
    "version": "17.0.1.0.0",
    "category": "Accounting/Accounting",
    "summary": "Fixed asset cost and depreciation movements by asset account",
    "license": "AGPL-3",
    "depends": ["account_asset_management", "report_xlsx"],
    "data": [
        "security/ir.model.access.csv",
        "views/depreciation_schedule.xml",
        "report/depreciation_schedule.xml",
    ],
    "installable": True,
}
