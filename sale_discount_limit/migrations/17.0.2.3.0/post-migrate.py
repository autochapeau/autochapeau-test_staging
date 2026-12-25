from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    # Reassign open reviews only. Posted decisions and confirmed orders retain their original history.
    teams = env["crm.team"].with_context(active_test=False).search([("discount_level", "!=", False)])
    teams._refresh_discount_orders()
