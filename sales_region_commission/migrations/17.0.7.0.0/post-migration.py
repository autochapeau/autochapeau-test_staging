def migrate(cr, version):
    # Metadata only. Never reprice calculated or booked historical commissions.
    cr.execute("""UPDATE sales_commission_entry entry SET gross_base = entry.base,
        discount_percent = line.discount
        FROM account_move_line line WHERE entry.invoice_line_id = line.id
        AND entry.entry_kind = 'sale' AND entry.gross_base IS NULL""")
