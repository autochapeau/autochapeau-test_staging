def migrate(cr, version):
    # Odoo validates inherited views while updating their parents, before it
    # loads the new workshop views. Update their field references first.
    cr.execute("""
        UPDATE ir_ui_view AS view
           SET arch_db = (
               SELECT jsonb_object_agg(lang, replace(arch, fields.old_ref, fields.new_ref))
                 FROM jsonb_each_text(view.arch_db) AS translated(lang, arch)
           )
          FROM ir_model_data AS xmlid
          JOIN (VALUES
              ('workshop_flow_work_order_form', 'name="user_id"', 'name="user_ids"'),
              ('workshop_material_preparation_form', 'name="user_id"', 'name="user_ids"'),
              ('workshop_material_preparation_tree', 'name="user_id"', 'name="user_ids"'),
              ('workshop_preparer_warehouse_form', 'workshop_preparer_id"', 'workshop_preparer_ids"')
          ) AS fields(view_xmlid, old_ref, new_ref) ON fields.view_xmlid = xmlid.name
         WHERE xmlid.module = 'workorder_service_components'
           AND xmlid.model = 'ir.ui.view'
           AND xmlid.res_id = view.id
           AND view.arch_db IS NOT NULL
    """)
