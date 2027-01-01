"""Las facturas exportadas en un libro de Excel (.xlsx), sin librerías: un .xlsx es un ZIP con XML.

Funciones puras (sin Home Assistant). Dos hojas: las facturas, una por fila con las mismas columnas que
el CSV, y el resumen por año. Las fechas y los importes van como tales, así que se ordenan, se filtran
y se suman, y Excel los enseña con el formato de cada país. No hay fórmulas ni texto libre.

Es para mirarlo: lo que se vuelve a subir es el CSV.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any
from xml.sax.saxutils import escape

from .exportacion import _FECHAS, _IMPORTES, CABECERAS, COLUMNAS, TIPOS

HOJAS: dict[str, tuple[str, str]] = {
    "es": ("Facturas", "Por año"),
    "en": ("Bills", "By year"),
    "ca": ("Factures", "Per any"),
    "gl": ("Facturas", "Por ano"),
    "eu": ("Fakturak", "Urteka"),
}
# Columnas del resumen por año, en orden. Las dos últimas, solo si ha habido bono.
CABECERAS_ANIO: dict[str, dict[str, str]] = {
    "es": {
        "anio": "Año",
        "facturas": "Facturas",
        "reales": "Facturas reales",
        "kwh": "kWh",
        "pagado": "Total (€)",
        "ahorro_bono": "Ahorro estimado con el bono (€)",
        "con_ahorro": "Facturas con el ahorro calculado",
    },
    "en": {
        "anio": "Year",
        "facturas": "Bills",
        "reales": "Actual bills",
        "kwh": "kWh",
        "pagado": "Total (€)",
        "ahorro_bono": "Estimated bono social savings (€)",
        "con_ahorro": "Bills with savings calculated",
    },
    "ca": {
        "anio": "Any",
        "facturas": "Factures",
        "reales": "Factures reals",
        "kwh": "kWh",
        "pagado": "Total (€)",
        "ahorro_bono": "Estalvi estimat amb el bo (€)",
        "con_ahorro": "Factures amb l'estalvi calculat",
    },
    "gl": {
        "anio": "Ano",
        "facturas": "Facturas",
        "reales": "Facturas reais",
        "kwh": "kWh",
        "pagado": "Total (€)",
        "ahorro_bono": "Aforro estimado co bono (€)",
        "con_ahorro": "Facturas co aforro calculado",
    },
    "eu": {
        "anio": "Urtea",
        "facturas": "Fakturak",
        "reales": "Benetako fakturak",
        "kwh": "kWh",
        "pagado": "Guztira (€)",
        "ahorro_bono": "Bonuarekin aurreztutakoa, zenbatetsia (€)",
        "con_ahorro": "Aurreztutakoa kalkulatuta duten fakturak",
    },
}
_SOLO_CON_BONO = ("ahorro_bono", "con_ahorro")

# Estilos de celda: su posición en <cellXfs>.
_NORMAL, _CABECERA, _FECHA, _EUROS, _ENTERO, _DECIMALES, _CENTRADO = range(7)
_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_NS_TIPOS = "http://schemas.openxmlformats.org/package/2006/content-types"
_TIPO = "application/vnd.openxmlformats-officedocument.spreadsheetml"
_BORDE = '<{0} style="thin"><color rgb="FFD9D9D9"/></{0}>'
# El formato 14 es la fecha corta: cada Excel la enseña con el orden de su país.
_ESTILOS = (
    f'{_XML}<styleSheet xmlns="{_NS}">'
    '<numFmts count="2"><numFmt numFmtId="164" formatCode="#,##0.00\\ &quot;€&quot;"/>'
    '<numFmt numFmtId="165" formatCode="#,##0.000"/></numFmts>'
    '<fonts count="2"><font><sz val="11"/><name val="Calibri"/><family val="2"/></font>'
    '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/><family val="2"/></font></fonts>'
    '<fills count="3"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill>'
    '<fill><patternFill patternType="solid"><fgColor rgb="FF1F5FA8"/><bgColor indexed="64"/>'
    "</patternFill></fill>"
    "</fills>"
    '<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border>'
    f"<border>{''.join(map(_BORDE.format, ('left', 'right', 'top', 'bottom')))}<diagonal/></border>"
    "</borders>"
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="7">'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1"/>'
    '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" '
    'applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
    + "".join(
        f'<xf numFmtId="{formato}" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" '
        'applyBorder="1"/>'
        for formato in (14, 164, 3, 165)
    )
    + '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1">'
    '<alignment horizontal="center"/></xf></cellXfs>'
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    "</styleSheet>"
)


def _celda(ref: str, valor: Any, estilo: int) -> str:
    """Una celda: vacía, texto, número o fecha (para Excel, los días que van desde el 30-12-1899)."""
    if valor is None or valor == "":
        return f'<c r="{ref}" s="{_NORMAL}"/>'
    if estilo == _FECHA:
        valor = (date.fromisoformat(valor) - date(1899, 12, 30)).days
    elif isinstance(valor, str):
        return f'<c r="{ref}" s="{estilo}" t="inlineStr"><is><t>{escape(valor)}</t></is></c>'
    return f'<c r="{ref}" s="{estilo}"><v>{valor}</v></c>'


def _hoja(cabeceras: Sequence[str], filas: Sequence[Sequence[tuple[Any, int]]], anchos: Sequence[int]) -> str:
    """El XML de una hoja, con la primera fila fija y el filtro puesto."""
    letras = [chr(ord("A") + i) for i in range(len(cabeceras))]  # nunca hay más de 26 columnas
    todas = [[(c, _CABECERA) for c in cabeceras], *filas]
    datos = "".join(
        f'<row r="{n}"{' ht="48" customHeight="1"' if n == 1 else ""}>'
        + "".join(_celda(f"{x}{n}", v, e) for x, (v, e) in zip(letras, fila, strict=True))
        + "</row>"
        for n, fila in enumerate(todas, start=1)
    )
    rango = f"A1:{letras[-1]}{len(todas)}"
    columnas = "".join(
        f'<col min="{i}" max="{i}" width="{a}" customWidth="1"/>' for i, a in enumerate(anchos, start=1)
    )
    return (
        f'{_XML}<worksheet xmlns="{_NS}"><sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>'
        f'<dimension ref="{rango}"/>'
        '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" '
        'state="frozen"/><selection pane="bottomLeft" activeCell="A2" sqref="A2"/></sheetView></sheetViews>'
        f'<sheetFormatPr defaultRowHeight="15"/><cols>{columnas}</cols><sheetData>{datos}</sheetData>'
        f'<autoFilter ref="{rango}"/>'
        '<pageSetup paperSize="9" orientation="landscape" fitToWidth="1" fitToHeight="0"/></worksheet>'
    )


def _hoja_facturas(filas: Iterable[Mapping[str, Any]], idioma: str) -> str:
    def _con_estilo(columna: str, valor: Any) -> tuple[Any, int]:
        if columna == "tipo":
            return TIPOS[idioma].get(valor, ""), _CENTRADO
        if columna in _FECHAS:
            return valor, _FECHA
        if columna in _IMPORTES:
            return valor, _EUROS
        return valor, _DECIMALES if isinstance(valor, float) else _ENTERO

    return _hoja(
        list(CABECERAS[idioma].values()),
        [[_con_estilo(c, f.get(c)) for c in COLUMNAS] for f in filas],
        [12 if c in _FECHAS or c.startswith("kwh") else 17 if c in _IMPORTES else 13 for c in COLUMNAS],
    )


def _hoja_anios(resumen: Iterable[Mapping[str, Any]], idioma: str, bono: bool) -> str:
    columnas = [c for c in CABECERAS_ANIO[idioma] if bono or c not in _SOLO_CON_BONO]
    estilos = {"anio": _NORMAL, "pagado": _EUROS, "ahorro_bono": _EUROS}  # el año, sin punto de miles
    return _hoja(
        [CABECERAS_ANIO[idioma][c] for c in columnas],
        [[(a[c], estilos.get(c, _ENTERO)) for c in columnas] for a in resumen],
        [18 if c in ("pagado", *_SOLO_CON_BONO) else 12 for c in columnas],
    )


def libro_excel(
    filas: Sequence[Mapping[str, Any]], resumen: Sequence[Mapping[str, Any]], idioma: str, bono: bool
) -> bytes:
    """El .xlsx con las facturas (`filas_exportadas`) y el resumen por año (`resumen_anual`)."""
    facturas, anios = HOJAS[idioma]
    partes = {
        "[Content_Types].xml": f'{_XML}<Types xmlns="{_NS_TIPOS}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{_TIPO}.sheet.main+xml"/>'
        f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{_TIPO}.worksheet+xml"/>'
        f'<Override PartName="/xl/worksheets/sheet2.xml" ContentType="{_TIPO}.worksheet+xml"/>'
        f'<Override PartName="/xl/styles.xml" ContentType="{_TIPO}.styles+xml"/></Types>',
        "_rels/.rels": f'{_XML}<Relationships xmlns="{_NS_REL}">'
        f'<Relationship Id="rId1" Type="{_NS_R}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'{_XML}<workbook xmlns="{_NS}" xmlns:r="{_NS_R}"><sheets>'
        f'<sheet name="{facturas}" sheetId="1" r:id="rId1"/><sheet name="{anios}" sheetId="2" r:id="rId2"/>'
        "</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": f'{_XML}<Relationships xmlns="{_NS_REL}">'
        f'<Relationship Id="rId1" Type="{_NS_R}/worksheet" Target="worksheets/sheet1.xml"/>'
        f'<Relationship Id="rId2" Type="{_NS_R}/worksheet" Target="worksheets/sheet2.xml"/>'
        f'<Relationship Id="rId3" Type="{_NS_R}/styles" Target="styles.xml"/></Relationships>',
        "xl/styles.xml": _ESTILOS,
        "xl/worksheets/sheet1.xml": _hoja_facturas(filas, idioma),
        "xl/worksheets/sheet2.xml": _hoja_anios(resumen, idioma, bono),
    }
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as libro:
        for nombre, xml in partes.items():
            libro.writestr(nombre, xml)
    return salida.getvalue()
