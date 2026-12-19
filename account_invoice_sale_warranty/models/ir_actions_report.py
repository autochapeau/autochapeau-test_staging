from base64 import b64decode
from io import BytesIO

from odoo import models
from odoo.tools.pdf import NameObject, OdooPdfFileReader, OdooPdfFileWriter, PdfFileReader


class IrActionsReport(models.Model):
    _inherit = "ir.actions.report"

    def _render_qweb_pdf_prepare_streams(self, report_ref, data, res_ids=None):
        streams = super()._render_qweb_pdf_prepare_streams(
            report_ref, data, res_ids=res_ids
        )
        if (
            not res_ids
            or not self._is_invoice_report(report_ref)
            or (data or {}).get("proforma")
            or self.env.context.get("proforma_invoice")
        ):
            return streams

        invoices = self.env["account.move"].browse(res_ids)
        invoices.check_access_rights("read")
        invoices.check_access_rule("read")
        footers = {
            invoice.id: self._get_sale_warranty_footers(invoice)
            for invoice in invoices
            if invoice.move_type == "out_invoice" and invoice.state == "posted"
        }
        footers = {invoice_id: files for invoice_id, files in footers.items() if files}
        if not footers:
            return streams

        # If wkhtmltopdf could not split a batch, render each invoice separately
        # so the warranty follows its own invoice instead of the entire batch.
        if False in streams:
            batch_streams = streams
            streams = {}
            for invoice in invoices:
                streams.update(super()._render_qweb_pdf_prepare_streams(
                    report_ref, dict(data or {}), res_ids=invoice.ids
                ))
            for result in batch_streams.values():
                if result["stream"]:
                    result["stream"].close()

        for invoice_id, files in footers.items():
            result = streams[invoice_id]
            original = result["stream"]
            result["stream"] = self._append_sale_warranty_footers(original, files)
            original.close()
        return streams

    def _get_sale_warranty_footers(self, invoice):
        # The invoice access check precedes reading the linked orders, which
        # accountants can invoice and print without a Sales role.
        sale_lines = invoice.sudo().invoice_line_ids.filtered(
            lambda line: line.display_type == "product" and not line.is_downpayment
        ).sale_line_ids.filtered(lambda line: not line.is_downpayment)
        orders = sale_lines.order_id.filtered(
            lambda order: order.company_id == invoice.company_id
        ).with_context(bin_size=False, bin_size_sale_footer=False)
        footers = {}
        for order in orders.sorted("id"):
            template_footer = order.sale_order_template_id.sale_footer
            footer = template_footer or order.company_id.sale_footer
            if footer:
                footers.setdefault(footer, None)
        return tuple(footers)

    @staticmethod
    def _append_sale_warranty_footers(invoice_stream, footers):
        invoice_stream.seek(0)
        invoice_reader = OdooPdfFileReader(invoice_stream, strict=False)
        writer = OdooPdfFileWriter()
        # Keep the invoice document catalog and attachments, including e-invoice XML.
        writer.cloneReaderDocumentRoot(invoice_reader)
        if not writer.getNumPages():
            # Older PyPDF2 versions clone the catalog without importing the page tree.
            writer.appendPagesFromReader(invoice_reader)
            writer._root_object[NameObject("/Pages")] = writer._pages
        footer_streams = [BytesIO(b64decode(footer)) for footer in footers]
        try:
            for footer_stream in footer_streams:
                footer_reader = PdfFileReader(footer_stream, strict=False)
                writer.appendPagesFromReader(footer_reader)
            output = BytesIO()
            writer.write(output)
            output.seek(0)
            return output
        finally:
            for footer_stream in footer_streams:
                footer_stream.close()
