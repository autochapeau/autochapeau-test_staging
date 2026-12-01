from odoo import fields, models


class UomCategory(models.Model):
    _inherit = "uom.category"

    active = fields.Boolean(default=True)
