import io

import xlsxwriter
from xlsxwriter.utility import xl_col_to_name
from django.http import HttpResponse
from django.utils.translation import gettext as _

from kmuhelper.modules.stats.vat_report import VatSalesReport


def _write_metadata_block(worksheet, report: VatSalesReport, formats: dict) -> int:
    """Write report settings, generation date, and warnings at the top of a sheet.

    Returns the next available row index (including a blank separator row).
    """
    row = 0
    worksheet.write(row, 0, str(_("MWST-Abrechnung (Verkauf)")), formats["title"])
    row += 1

    if report.payment_receiver is not None:
        receiver_text = report.payment_receiver.admin_name
        if report.payment_receiver.swiss_uid:
            receiver_text += f" ({report.payment_receiver.swiss_uid})"
    else:
        receiver_text = str(_("Alle Zahlungsempfänger"))

    metadata_rows = [
        (str(_("Erstellt am")), report.generated_at.strftime("%Y-%m-%d %H:%M:%S")),
        (
            str(_("Zeitraum")),
            f"{report.date_from.isoformat()} – {report.date_to.isoformat()}",
        ),
        (str(_("Abrechnungsart")), report.accounting_mode_label),
        (str(_("Zahlungsempfänger")), receiver_text),
        (str(_("Anzahl Bestellungen")), report.order_count),
    ]

    for label, value in metadata_rows:
        worksheet.write(row, 0, label, formats["meta_label"])
        worksheet.write(row, 1, value, formats["meta_value"])
        row += 1

    if report.warnings:
        row += 1
        worksheet.write(row, 0, str(_("Hinweise")), formats["warning_label"])
        for idx, warning in enumerate(report.warnings):
            worksheet.write(row + idx, 1, warning.message, formats["warning_value"])
        row += len(report.warnings)

    return row + 1


def _write_vat_footer_rows(
    worksheet,
    footer_start_row: int,
    data_start_row: int,
    data_end_row: int,
    sum_col: int,
    vat_rates: list,
    formats: dict,
    extra_sum_cols: list[int] | None = None,
):
    """Write the 3 VAT footer rows (Netto, MwSt-Betrag, Brutto) using Excel formulas."""
    net_row = footer_start_row
    vat_row = footer_start_row + 1
    gross_row = footer_start_row + 2

    worksheet.write(net_row, 0, str(_("Total exkl. MwSt (Netto)")), formats["footer_label"])
    worksheet.write(vat_row, 0, str(_("MwSt-Betrag")), formats["footer_label"])
    worksheet.write(gross_row, 0, str(_("Total inkl. MwSt (Brutto)")), formats["footer_label_bold"])

    # Fill label row styling across columns before sum columns
    first_numeric_col = min([sum_col] + (extra_sum_cols or []))
    for col in range(1, first_numeric_col):
        worksheet.write_blank(net_row, col, None, formats["footer_label"])
        worksheet.write_blank(vat_row, col, None, formats["footer_label"])
        worksheet.write_blank(gross_row, col, None, formats["footer_label_bold"])

    has_data = data_end_row >= data_start_row

    # Optional extra gross columns on the order sheet (e.g., cached_sum, paid_amount)
    for col in extra_sum_cols or []:
        col_letter = xl_col_to_name(col)
        worksheet.write_blank(net_row, col, None, formats["footer_currency"])
        worksheet.write_blank(vat_row, col, None, formats["footer_currency"])
        if has_data:
            worksheet.write_formula(
                gross_row,
                col,
                f"=SUM({col_letter}{data_start_row + 1}:{col_letter}{data_end_row + 1})",
                formats["footer_currency_bold"],
            )
        else:
            worksheet.write_number(gross_row, col, 0.0, formats["footer_currency_bold"])

    # Fill any gap columns between extra_sum_cols and sum_col
    for col in range(first_numeric_col, sum_col):
        if col not in (extra_sum_cols or []):
            worksheet.write_blank(net_row, col, None, formats["footer_label"])
            worksheet.write_blank(vat_row, col, None, formats["footer_label"])
            worksheet.write_blank(gross_row, col, None, formats["footer_label_bold"])

    # Per-rate columns
    rate_col_start = sum_col + 1
    for i, rate in enumerate(vat_rates):
        col = rate_col_start + i
        col_letter = xl_col_to_name(col)
        if has_data:
            worksheet.write_formula(
                net_row,
                col,
                f"=SUM({col_letter}{data_start_row + 1}:{col_letter}{data_end_row + 1})",
                formats["footer_currency"],
            )
        else:
            worksheet.write_number(net_row, col, 0.0, formats["footer_currency"])

        rate_factor = float(rate) / 100.0
        worksheet.write_formula(
            vat_row,
            col,
            f"={col_letter}{net_row + 1}*{rate_factor}",
            formats["footer_currency"],
        )
        worksheet.write_formula(
            gross_row,
            col,
            f"={col_letter}{net_row + 1}+{col_letter}{vat_row + 1}",
            formats["footer_currency_bold"],
        )

    # Total Summe column
    sum_letter = xl_col_to_name(sum_col)
    if has_data:
        worksheet.write_formula(
            net_row,
            sum_col,
            f"=SUM({sum_letter}{data_start_row + 1}:{sum_letter}{data_end_row + 1})",
            formats["footer_currency"],
        )
    else:
        worksheet.write_number(net_row, sum_col, 0.0, formats["footer_currency"])

    if vat_rates:
        first_rate_letter = xl_col_to_name(rate_col_start)
        last_rate_letter = xl_col_to_name(rate_col_start + len(vat_rates) - 1)
        worksheet.write_formula(
            vat_row,
            sum_col,
            f"=SUM({first_rate_letter}{vat_row + 1}:{last_rate_letter}{vat_row + 1})",
            formats["footer_currency"],
        )
    else:
        worksheet.write_number(vat_row, sum_col, 0.0, formats["footer_currency"])

    worksheet.write_formula(
        gross_row,
        sum_col,
        f"={sum_letter}{net_row + 1}+{sum_letter}{vat_row + 1}",
        formats["footer_currency_bold"],
    )


def build_vat_sales_xlsx(report: VatSalesReport) -> bytes:
    """Generate the .xlsx workbook bytes for a VatSalesReport."""
    output = io.BytesIO()
    workbook = xlsxwriter.Workbook(output, {"in_memory": True})

    formats = {
        "title": workbook.add_format({"bold": True, "font_size": 14}),
        "meta_label": workbook.add_format({"bold": True}),
        "meta_value": workbook.add_format({}),
        "warning_label": workbook.add_format({"bold": True, "font_color": "#9C6500"}),
        "warning_value": workbook.add_format({"font_color": "#9C6500", "bg_color": "#FFEB9C"}),
        "header": workbook.add_format(
            {
                "bold": True,
                "bg_color": "#D9E1F2",
                "border": 1,
                "align": "left",
            }
        ),
        "header_right": workbook.add_format(
            {
                "bold": True,
                "bg_color": "#D9E1F2",
                "border": 1,
                "align": "right",
            }
        ),
        "text": workbook.add_format({"align": "left"}),
        "int": workbook.add_format({"num_format": "#,##0", "align": "right"}),
        "currency": workbook.add_format({"num_format": "#,##0.00", "align": "right"}),
        "percent": workbook.add_format({"num_format": "0.0%", "align": "right"}),
        "percent_2": workbook.add_format({"num_format": "0.00%", "align": "right"}),
        "date": workbook.add_format({"num_format": "yyyy-mm-dd", "align": "left"}),
        "footer_label": workbook.add_format({"bold": True, "top": 1, "bg_color": "#F2F2F2"}),
        "footer_label_bold": workbook.add_format(
            {"bold": True, "top": 1, "bottom": 6, "bg_color": "#E9EDF4"}
        ),
        "footer_currency": workbook.add_format(
            {
                "bold": True,
                "top": 1,
                "bg_color": "#F2F2F2",
                "num_format": "#,##0.00",
                "align": "right",
            }
        ),
        "footer_currency_bold": workbook.add_format(
            {
                "bold": True,
                "top": 1,
                "bottom": 6,
                "bg_color": "#E9EDF4",
                "num_format": "#,##0.00",
                "align": "right",
            }
        ),
    }

    rate_cols = report.vat_rate_columns

    # --- Sheet 1: Nach Produkt ---
    ws_prod = workbook.add_worksheet(str(_("Nach Produkt")))
    header_row = _write_metadata_block(ws_prod, report, formats)

    prod_headers = [
        (str(_("ArtNr")), False),
        (str(_("Typ")), False),
        (str(_("Name")), False),
        (str(_("Einzelpreis")), True),
        (str(_("Skonto %")), True),
        (str(_("Anzahl")), True),
        (str(_("Satz")), True),
        (str(_("Summe")), True),
    ] + [(str(_("Summe %(rate)s")) % {"rate": label}, True) for _rate, label in rate_cols]

    for col, (label, right_align) in enumerate(prod_headers):
        ws_prod.write(
            header_row, col, label, formats["header_right"] if right_align else formats["header"]
        )

    data_start_row = header_row + 1
    row_idx = data_start_row
    for item in report.product_rows:
        ws_prod.write(row_idx, 0, item.article_number, formats["text"])
        ws_prod.write(row_idx, 1, item.item_type, formats["text"])
        ws_prod.write(row_idx, 2, item.name, formats["text"])
        ws_prod.write_number(row_idx, 3, float(item.unit_price), formats["currency"])
        ws_prod.write_number(row_idx, 4, float(item.skonto_percent) / 100.0, formats["percent_2"])
        ws_prod.write_number(row_idx, 5, item.quantity, formats["int"])
        ws_prod.write_number(row_idx, 6, float(item.vat_rate) / 100.0, formats["percent"])
        ws_prod.write_number(row_idx, 7, float(item.net_sum), formats["currency"])

        for i, (rate, _label) in enumerate(rate_cols):
            val = item.rate_sums.get(rate)
            if val is not None:
                ws_prod.write_number(row_idx, 8 + i, float(val), formats["currency"])
        row_idx += 1

    _write_vat_footer_rows(
        worksheet=ws_prod,
        footer_start_row=row_idx,
        data_start_row=data_start_row,
        data_end_row=row_idx - 1,
        sum_col=7,
        vat_rates=report.vat_rates,
        formats=formats,
    )

    ws_prod.set_column(0, 0, 18)
    ws_prod.set_column(1, 1, 12)
    ws_prod.set_column(2, 2, 42)
    ws_prod.set_column(3, 6, 13)
    ws_prod.set_column(7, 7 + len(rate_cols), 15)

    # --- Sheet 2: Nach Bestellung ---
    ws_ord = workbook.add_worksheet(str(_("Nach Bestellung")))
    ord_header_row = _write_metadata_block(ws_ord, report, formats)

    ord_headers = [
        (str(_("Bestell-Nr.")), False),
        (str(_("Kunden-ID")), True),
        (str(_("Rechnungsdatum")), False),
        (str(_("Zahlungsdatum")), False),
        (str(_("Status")), False),
        (str(_("Rechnungstotal (Brutto)")), True),
        (str(_("Bezahlter Betrag")), True),
        (str(_("Skonto %")), True),
        (str(_("Summe")), True),
    ] + [(str(_("Summe %(rate)s")) % {"rate": label}, True) for _rate, label in rate_cols]

    for col, (label, right_align) in enumerate(ord_headers):
        ws_ord.write(
            ord_header_row,
            col,
            label,
            formats["header_right"] if right_align else formats["header"],
        )

    ord_data_start = ord_header_row + 1
    row_idx = ord_data_start
    for ord_row in report.order_rows:
        ws_ord.write_number(row_idx, 0, ord_row.order_id, formats["int"])
        if ord_row.customer_id is not None:
            ws_ord.write_number(row_idx, 1, ord_row.customer_id, formats["int"])
        else:
            ws_ord.write(row_idx, 1, "-", formats["text"])
        if ord_row.invoice_date is not None:
            ws_ord.write_datetime(row_idx, 2, ord_row.invoice_date, formats["date"])
        if ord_row.paid_on is not None:
            ws_ord.write_datetime(row_idx, 3, ord_row.paid_on, formats["date"])
        ws_ord.write(row_idx, 4, ord_row.status_display, formats["text"])
        ws_ord.write_number(row_idx, 5, float(ord_row.cached_sum), formats["currency"])
        if ord_row.paid_amount is not None:
            ws_ord.write_number(row_idx, 6, float(ord_row.paid_amount), formats["currency"])
        ws_ord.write_number(row_idx, 7, float(ord_row.skonto_percent) / 100.0, formats["percent_2"])
        ws_ord.write_number(row_idx, 8, float(ord_row.net_sum), formats["currency"])

        for i, (rate, _label) in enumerate(rate_cols):
            val = ord_row.rate_sums.get(rate)
            if val is not None:
                ws_ord.write_number(row_idx, 9 + i, float(val), formats["currency"])
        row_idx += 1

    _write_vat_footer_rows(
        worksheet=ws_ord,
        footer_start_row=row_idx,
        data_start_row=ord_data_start,
        data_end_row=row_idx - 1,
        sum_col=8,
        vat_rates=report.vat_rates,
        formats=formats,
        extra_sum_cols=[5, 6],
    )

    ws_ord.set_column(0, 1, 14)
    ws_ord.set_column(2, 3, 15)
    ws_ord.set_column(4, 4, 18)
    ws_ord.set_column(5, 6, 20)
    ws_ord.set_column(7, 7, 12)
    ws_ord.set_column(8, 8 + len(rate_cols), 15)

    workbook.close()
    output.seek(0)
    return output.getvalue()


def build_vat_sales_xlsx_response(report: VatSalesReport) -> HttpResponse:
    """Return a Django HttpResponse serving the .xlsx file download."""
    data = build_vat_sales_xlsx(report)
    filename = f"mwst-verkauf_{report.date_from.isoformat()}_{report.date_to.isoformat()}.xlsx"
    response = HttpResponse(
        data,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
