"""Representaciones del mismo conjunto inmutable, sin volver a consultar stock."""
from datetime import datetime
from decimal import Decimal
from html import escape
from io import BytesIO
from pathlib import Path
import re

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
import reportlab
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from .reports import ReportError, display_cell, report_metadata

FONT_ROOT = Path(reportlab.__file__).resolve().parent / "fonts"
pdfmetrics.registerFont(TTFont("InventorySans", str(FONT_ROOT / "Vera.ttf")))
pdfmetrics.registerFont(TTFont("InventorySansBold", str(FONT_ROOT / "VeraBd.ttf")))
GREEN = "283F32"


def _literal(cell, value):
    text = str(value)
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
        raise ReportError("El texto contiene caracteres de control no admitidos en XLSX. Solicite revisión de ese registro.")
    cell.value = text
    cell.data_type = "s"  # Incluso =, +, @ y códigos de error son datos literales.


def _spreadsheet_cell(cell, value, kind):
    if kind in {"quantity", "money", "unit_cost"}:
        cell.value = Decimal(value)
        # Formato variable evita un separador decimal vacío en cantidades enteras.
        fraction = value.partition(".")[2].rstrip("0")
        cell.number_format = "#,##0.00" if kind=="money" else "#,##0" + ("."+"0"*len(fraction) if fraction else "")
    elif kind=="date":
        cell.value = timezone.localtime(datetime.fromisoformat(value)).replace(tzinfo=None)
        cell.number_format = "dd/mm/yyyy hh:mm:ss"
    else:
        _literal(cell,value)
    cell.alignment = Alignment(vertical="top",wrap_text=kind=="text")


def render_xlsx(report):
    workbook = Workbook()
    data = workbook.active
    data.title = "Datos"
    exact = workbook.create_sheet("Exactos")
    metadata = workbook.create_sheet("Consulta")
    headings = [item[0] for item in report["columns"]]
    for sheet in [data, exact]:
        for index, label in enumerate(headings,1):
            cell = sheet.cell(1,index)
            _literal(cell,label)
            cell.fill = PatternFill("solid",fgColor=GREEN)
            cell.font = Font(color="FFFFFF",bold=True)
        sheet.freeze_panes = "A2"
        sheet.print_title_rows = "1:1"
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.orientation = "landscape"
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
        for index, (label, kind) in enumerate(report["columns"],1):
            sheet.column_dimensions[get_column_letter(index)].width = 23 if kind!="text" else 28
    for index, row in enumerate(report["rows"],2):
        for column, (value, (_, kind)) in enumerate(zip(row,report["columns"]),1):
            _spreadsheet_cell(data.cell(index,column),value,kind)
            _literal(exact.cell(index,column),value)
    data.auto_filter.ref = data.dimensions
    exact.auto_filter.ref = exact.dimensions
    for index, (label, value) in enumerate([
        *report_metadata(report), ("Filas",str(len(report["rows"]))), ("Referencia",report["id"]),
        ("Alcance","Datos de demostración. Físico registrado; sin reservas/calidad históricas."),
        ("Precisión","Excel limita la precisión numérica; Exactos conserva decimales originales como texto."),
        ("Presentación","Importes a dos decimales; unitarios hasta seis. Totales calculados antes de redondear; las líneas visibles pueden diferir un centavo de su suma."),
        ("Maestros","Nombres y familias actuales; no se promete su versión histórica."),
    ],1):
        _literal(metadata.cell(index,1),label)
        _literal(metadata.cell(index,2),value)
    summary_start = metadata.max_row + 2
    for index, label in enumerate(["Concepto","Cantidad","Unidad","Valor BOB","Cantidad exacta","Valor BOB exacto"],1):
        _literal(metadata.cell(summary_start,index),label)
        metadata.cell(summary_start,index).font=Font(bold=True)
    for row_index, item in enumerate(report["summary"],summary_start+1):
        _literal(metadata.cell(row_index,1),item["label"])
        if "quantity" in item:
            _spreadsheet_cell(metadata.cell(row_index,2),item["quantity"],"quantity")
            _literal(metadata.cell(row_index,3),item["unit"])
            _literal(metadata.cell(row_index,5),item["quantity"])
        if "value" in item:
            _spreadsheet_cell(metadata.cell(row_index,4),item["value"],"money")
            _literal(metadata.cell(row_index,6),item["value"])
    for column,width in {"A":30,"B":65,"C":18,"D":26,"E":30,"F":30}.items():
        metadata.column_dimensions[column].width=width
    for row in metadata:
        for cell in row:
            cell.alignment=Alignment(vertical="top",wrap_text=True)
    result = BytesIO()
    workbook.save(result)
    return result.getvalue()


def _pdf_text(value):
    text = str(value)
    glyphs = pdfmetrics.getFont("InventorySans").face.charToGlyph
    if any(ord(char) not in glyphs and char not in "\n\r\t" for char in text):
        raise ReportError("El PDF no dispone de un glifo para algún carácter del reporte. Use XLSX para conservar el texto completo.")
    return escape(text).replace("\n","<br/>")


def render_pdf(report):
    output = BytesIO()
    width,height = landscape(A4)
    document = SimpleDocTemplate(output,pagesize=(width,height),leftMargin=30,rightMargin=30,
        topMargin=32,bottomMargin=38,title=report["title"],author=report["actor"])
    normal = ParagraphStyle("ReportBody",fontName="InventorySans",fontSize=8,leading=11,
        textColor=colors.HexColor("#25322c"),wordWrap="CJK")
    heading = ParagraphStyle("ReportHeading",parent=normal,fontName="InventorySansBold",fontSize=15,leading=20,spaceAfter=8)
    cell_style = ParagraphStyle("ReportCell",parent=normal,fontSize=7.5,leading=10)
    numeric_style = ParagraphStyle("ReportNumeric",parent=cell_style,alignment=TA_RIGHT)
    header_style = ParagraphStyle("ReportHeader",parent=cell_style,fontName="InventorySansBold",textColor=colors.white)
    story = [Paragraph(_pdf_text(report["title"]),heading)]
    for label,value in report_metadata(report):
        story.append(Paragraph(_pdf_text(f"{label}: {value}"),normal))
    story.append(Paragraph("America/La_Paz. Datos de demostración; maestros actuales. Físico registrado, sin reservas/calidad históricas.",normal))
    story.append(Paragraph("Importes a dos decimales; unitarios hasta seis. Totales calculados antes de redondear; la suma visible de líneas puede diferir un centavo. XLSX: originales en Exactos.",normal))
    story.append(Spacer(1,10))
    for item in report["summary"]:
        text = item["label"] + ": "
        if "quantity" in item:
            text += display_cell(item["quantity"],"quantity") + " " + item["unit"]
        if "value" in item:
            text += (" | " if "quantity" in item else "") + display_cell(item["value"],"money") + " BOB"
        story.append(Paragraph(_pdf_text(text),normal))
    story.append(Spacer(1,10))
    if report["kind"]=="stock":
        labels=[item[0] for item in report["columns"]]
        widths=[95,200,125,70,110,width-60-600]
        rows=[[(display_cell(value,kind),kind in {"quantity","money"})
            for value,(_,kind) in zip(row,report["columns"])] for row in report["rows"]]
    else:
        unit=report["summary"][0]["unit"]
        labels=["Movimiento / fecha","Documento /\nresponsable","Lote / ubicación","Tipo",
            f"Cantidad {unit}","Unitario BOB","Importe BOB",f"Saldo {unit} / valor BOB"]
        widths=[91,115,120,60,65,76,76,width-60-603]
        rows=[]
        for row in report["rows"]:
            movement,stamp,reference,lot,location,actor,kind,quantity,cost,amount,balance_q,balance_v=row
            rows.append([(f"#{movement}\n{display_cell(stamp,'date')}",False),(f"{reference}\n{actor}",False),
                (f"{lot}\n{location}",False),(kind,False),(display_cell(quantity,'quantity'),True),
                (display_cell(cost,'unit_cost'),True),(display_cell(amount,'money'),True),
                (f"{display_cell(balance_q,'quantity')}\n{display_cell(balance_v,'money')} BOB",True)])
    table_data=[[Paragraph(_pdf_text(label),header_style) for label in labels]]
    for row in rows:
        table_data.append([Paragraph(_pdf_text(value),numeric_style if numeric else cell_style) for value,numeric in row])
    if not rows:
        story.append(Paragraph("Sin movimientos o existencias para los filtros indicados.",normal))
    table=LongTable(table_data,colWidths=widths,repeatRows=1,hAlign="LEFT")
    table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#283f32")),
        ("VALIGN",(0,0),(-1,-1),"TOP"),("LEFTPADDING",(0,0),(-1,-1),6),
        ("RIGHTPADDING",(0,0),(-1,-1),6),("TOPPADDING",(0,0),(-1,-1),6),
        ("BOTTOMPADDING",(0,0),(-1,-1),6),("LINEBELOW",(0,0),(-1,-1),0.3,colors.HexColor("#deded2")),
        ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#f7f5ef")])]))
    story.append(table)
    def footer(canvas,doc):
        canvas.saveState()
        canvas.setFont("InventorySans",7)
        canvas.setFillColor(colors.HexColor("#657168"))
        canvas.drawString(30,22,"Inventario - Datos de demostración - Consulta " + report["id"][:8])
        canvas.drawRightString(width-30,22,f"Página {doc.page}")
        canvas.restoreState()
    document.build(story,onFirstPage=footer,onLaterPages=footer)
    return output.getvalue()
