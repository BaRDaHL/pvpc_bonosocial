"""Exportar las facturas a un CSV, volver a leerlo y resumirlas por año (idea de @jmontane, #3).

Funciones puras (sin Home Assistant). El CSV lleva una fila por periodo cerrado. En todos los idiomas
menos el inglés va con «;» y coma decimal, que es como lo abre Excel aquí; en inglés, con «,» y punto.
No lleva ni el nombre del suministro ni ningún dato personal, y todas las celdas son fechas, números o
palabras fijas (no hay texto libre que una hoja de cálculo pudiera tomar por una fórmula).

El mismo fichero se puede volver a subir en «Factura real» o «Subir factura»: solo entran las facturas
reales. Las estimadas y calculadas se quedan fuera, porque la integración las vuelve a calcular.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from .factura_pdf import DatosFactura

MAX_BYTES_CSV = 1024 * 1024
MAX_FILAS_CSV = 400  # más de 30 años de facturas

# Columnas del CSV, en orden, con su cabecera en cada idioma. Se reconoce la de cualquiera de los cinco.
CABECERAS: dict[str, dict[str, str]] = {
    "es": {
        "inicio": "Inicio",
        "fin": "Fin",
        "emision": "Emisión",
        "kwh_p1": "kWh P1 (punta)",
        "kwh_p2": "kWh P2 (llano)",
        "kwh_p3": "kWh P3 (valle)",
        "kwh_total": "kWh total",
        "kwh_bonificados": "kWh bonificados",
        "total": "Total (€)",
        "estimado": "Estimado por la integración (€)",
        "tipo": "Tipo",
        "cnmc": "Total según la CNMC (€)",
        "cnmc_diferencia": "Diferencia con la CNMC (€)",
        "ahorro_bono": "Ahorro estimado con el bono (€)",
    },
    "en": {
        "inicio": "Start",
        "fin": "End",
        "emision": "Issue date",
        "kwh_p1": "kWh P1 (peak)",
        "kwh_p2": "kWh P2 (flat)",
        "kwh_p3": "kWh P3 (off-peak)",
        "kwh_total": "Total kWh",
        "kwh_bonificados": "Discounted kWh",
        "total": "Total (€)",
        "estimado": "Estimated by the integration (€)",
        "tipo": "Type",
        "cnmc": "Total according to the CNMC (€)",
        "cnmc_diferencia": "Difference with the CNMC (€)",
        "ahorro_bono": "Estimated bono social savings (€)",
    },
    "ca": {
        "inicio": "Inici",
        "fin": "Fi",
        "emision": "Emissió",
        "kwh_p1": "kWh P1 (punta)",
        "kwh_p2": "kWh P2 (pla)",
        "kwh_p3": "kWh P3 (vall)",
        "kwh_total": "kWh totals",
        "kwh_bonificados": "kWh bonificats",
        "total": "Total (€)",
        "estimado": "Estimat per la integració (€)",
        "tipo": "Tipus",
        "cnmc": "Total segons la CNMC (€)",
        "cnmc_diferencia": "Diferència amb la CNMC (€)",
        "ahorro_bono": "Estalvi estimat amb el bo (€)",
    },
    "gl": {
        "inicio": "Inicio",
        "fin": "Fin",
        "emision": "Emisión",
        "kwh_p1": "kWh P1 (punta)",
        "kwh_p2": "kWh P2 (chan)",
        "kwh_p3": "kWh P3 (val)",
        "kwh_total": "kWh totais",
        "kwh_bonificados": "kWh bonificados",
        "total": "Total (€)",
        "estimado": "Estimado pola integración (€)",
        "tipo": "Tipo",
        "cnmc": "Total segundo a CNMC (€)",
        "cnmc_diferencia": "Diferenza coa CNMC (€)",
        "ahorro_bono": "Aforro estimado co bono (€)",
    },
    "eu": {
        "inicio": "Hasiera",
        "fin": "Amaiera",
        "emision": "Jaulkipen-data",
        "kwh_p1": "kWh P1 (punta)",
        "kwh_p2": "kWh P2 (laua)",
        "kwh_p3": "kWh P3 (harana)",
        "kwh_total": "kWh guztira",
        "kwh_bonificados": "kWh hobaridunak",
        "total": "Guztira (€)",
        "estimado": "Integrazioak zenbatetsia (€)",
        "tipo": "Mota",
        "cnmc": "Guztira CNMCren arabera (€)",
        "cnmc_diferencia": "CNMCrekiko aldea (€)",
        "ahorro_bono": "Bonuarekin aurreztutakoa, zenbatetsia (€)",
    },
}
COLUMNAS = tuple(CABECERAS["es"])
_FECHAS = ("inicio", "fin", "emision")
_IMPORTES = ("total", "estimado", "cnmc", "cnmc_diferencia", "ahorro_bono")
# Las que hacen falta para volver a introducir una factura.
_OBLIGATORIAS = ("inicio", "fin", "kwh_p1", "kwh_p2", "kwh_p3", "total", "tipo")

TIPOS: dict[str, dict[str, str]] = {
    "es": {"conciliada": "real", "estimada": "estimada", "calculada": "calculada"},
    "en": {"conciliada": "actual", "estimada": "estimated", "calculada": "calculated"},
    "ca": {"conciliada": "real", "estimada": "estimada", "calculada": "calculada"},
    "gl": {"conciliada": "real", "estimada": "estimada", "calculada": "calculada"},
    "eu": {"conciliada": "benetakoa", "estimada": "zenbatetsia", "calculada": "kalkulatua"},
}


class CsvNoReconocido(ValueError):
    """El fichero no es un CSV exportado por la integración."""


# --- exportar ----------------------------------------------------------------------------


def clave_ahorro(c: Mapping[str, Any]) -> str:
    """Con qué factura se calculó un ahorro: si cambia el total o el consumo, ya no vale."""
    return f"{c['inicio']}|{c['fin']}|{c['total']}|{c.get('consumo')}"


def filas_exportadas(
    cerradas: Iterable[Mapping[str, Any]], ahorros: Mapping[str, str]
) -> list[dict[str, Any]]:
    """Los periodos cerrados con las columnas del CSV, en números (None donde no hay dato)."""

    def _euros(valor: Any) -> float | None:
        return None if valor is None else float(round(Decimal(str(valor)), 2))

    filas = []
    for c in cerradas:
        kwh = c.get("kwh") or {}
        real = c.get("estado") == "conciliada"
        por_periodo = {
            f"kwh_{p.lower()}": None
            if kwh.get(p) is None
            else (int(Decimal(kwh[p])) if real else float(round(Decimal(kwh[p]), 3)))
            for p in ("P1", "P2", "P3")
        }
        cnmc = c.get("cnmc") or {}
        filas.append(
            {
                "inicio": c["inicio"],
                "fin": c["fin"],
                "emision": c.get("emision"),
                **por_periodo,
                "kwh_total": c.get("consumo"),
                "kwh_bonificados": c.get("bonificados"),
                "total": _euros(c["total"]),
                "estimado": _euros(c.get("total_estimado")),
                "tipo": c.get("estado"),
                "cnmc": _euros(cnmc.get("total")),
                "cnmc_diferencia": _euros(cnmc.get("diferencia")),
                "ahorro_bono": _euros(ahorros.get(clave_ahorro(c))),
            }
        )
    return filas


def texto_csv(filas: Sequence[Mapping[str, Any]], idioma: str) -> str:
    """El CSV (sin la marca BOM, que la pone quien lo guarda en un fichero)."""
    coma = idioma != "en"
    salida = io.StringIO()
    escritor = csv.writer(salida, delimiter=";" if coma else ",", lineterminator="\r\n")
    escritor.writerow(CABECERAS[idioma].values())

    def _celda(columna: str, valor: Any) -> str:
        if valor is None:
            return ""
        if columna == "tipo":
            return TIPOS[idioma].get(valor, "")
        if columna in _IMPORTES:
            valor = f"{valor:.2f}"
        elif columna not in _FECHAS:
            valor = str(valor)
        return valor.replace(".", ",") if coma else valor

    for f in filas:
        escritor.writerow([_celda(c, f.get(c)) for c in COLUMNAS])
    return salida.getvalue()


def resumen_anual(filas: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Lo pagado, los kWh y lo ahorrado con el bono en cada año, del más reciente al más antiguo.

    Una factura cuenta entera en el año en que acaba su periodo: repartirla por días obligaría a
    inventar cuánto se gastó antes y después de Nochevieja. El ahorro es una estimación y suma solo
    los periodos que lo tienen (`con_ahorro`); sin ninguno, va sin dato."""
    anios: dict[int, dict[str, Any]] = {}
    for f in filas:
        anio = int(f["fin"][:4])
        a = anios.setdefault(
            anio,
            {"anio": anio, "facturas": 0, "reales": 0, "pagado": Decimal(0), "kwh": 0}
            | {"ahorro_bono": None, "con_ahorro": 0},
        )
        a["facturas"] += 1
        a["reales"] += f["tipo"] == "conciliada"
        a["pagado"] += Decimal(str(f["total"]))
        a["kwh"] += f["kwh_total"] or 0
        if f["ahorro_bono"] is not None:
            a["ahorro_bono"] = (a["ahorro_bono"] or Decimal(0)) + Decimal(str(f["ahorro_bono"]))
            a["con_ahorro"] += 1
    return [
        {
            **a,
            "pagado": float(a["pagado"]),
            "ahorro_bono": None if a["ahorro_bono"] is None else float(a["ahorro_bono"]),
        }
        for _, a in sorted(anios.items(), reverse=True)
    ]


# --- volver a leerlo ---------------------------------------------------------------------


def _normal(texto: str) -> str:
    return re.sub(r"\s+", " ", texto).strip().lower()


_COLUMNA_DE = {_normal(t): c for textos in CABECERAS.values() for c, t in textos.items()}
_TIPO_DE = {_normal(t): e for textos in TIPOS.values() for e, t in textos.items()}


def _fecha(texto: str, delimitador: str) -> date:
    """ISO, o como la deja Excel al guardar («12/08/2026» o «2026/08/12»).

    En un CSV con comas (Excel en inglés), «02/12/2026» puede ser febrero o diciembre: no se adivina."""
    if m := re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", texto):
        return date(int(m[1]), int(m[2]), int(m[3]))
    if delimitador == ";" and (m := re.fullmatch(r"(\d{1,2})[-/](\d{1,2})[-/](\d{4})", texto)):
        return date(int(m[3]), int(m[2]), int(m[1]))
    raise ValueError(f"Fecha no reconocida: {texto!r}")


def _numero(texto: str, delimitador: str) -> Decimal:
    """Número con el separador decimal del fichero. «1.234» en un CSV con «;» es ambiguo: se rechaza."""
    decimal, miles = (",", ".") if delimitador == ";" else (".", ",")
    if miles in texto:
        if decimal in texto and re.fullmatch(rf"-?\d{{1,3}}(\{miles}\d{{3}})+\{decimal}\d+", texto):
            texto = texto.replace(miles, "")
        elif miles == "." and re.fullmatch(r"-?\d+\.\d{1,2}", texto):
            decimal = "."  # editado a mano con punto decimal
        else:
            raise ValueError(f"Número ambiguo: {texto!r}")
    if not re.fullmatch(rf"-?\d+(\{decimal}\d+)?", texto):
        raise ValueError(f"Número no reconocido: {texto!r}")
    return Decimal(texto.replace(decimal, "."))


def _entero(texto: str, delimitador: str) -> int:
    valor = _numero(texto, delimitador)
    if valor != valor.to_integral_value():
        raise ValueError(f"kWh con decimales: {texto!r}")
    return int(valor)


def leer_csv(contenido: bytes) -> tuple[list[tuple[int, DatosFactura]], list[int], int]:
    """Lee un CSV exportado: (línea, factura real), líneas que no se entienden y cuántas filas no son
    facturas reales (estimadas o calculadas, que no se importan)."""
    try:
        texto = contenido.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = contenido.decode("cp1252", errors="replace")  # guardado por un Excel antiguo
    primera = texto.lstrip().split("\n", 1)[0]
    delimitador = ";" if primera.count(";") >= primera.count(",") else ","
    try:
        filas = list(csv.reader(io.StringIO(texto), delimiter=delimitador))
    except csv.Error as exc:
        raise CsvNoReconocido(str(exc)) from exc
    filas = [(n, f) for n, f in enumerate(filas, start=1) if any(c.strip() for c in f)]
    if not filas or len(filas) - 1 > MAX_FILAS_CSV:
        raise CsvNoReconocido("Vacío o con demasiadas filas")
    columnas = [_COLUMNA_DE.get(_normal(c)) for c in filas[0][1]]
    if not set(_OBLIGATORIAS) <= set(columnas):
        raise CsvNoReconocido("Faltan columnas")
    buenas: list[tuple[int, DatosFactura]] = []
    malas: list[int] = []
    no_reales = 0
    for n, celdas in filas[1:]:
        f = {c: v.strip() for c, v in zip(columnas, celdas, strict=False) if c}
        tipo = _TIPO_DE.get(_normal(f.get("tipo", "")))
        if tipo is None:
            malas.append(n)
            continue
        if tipo != "conciliada":
            no_reales += 1
            continue
        try:
            factura = DatosFactura(
                comercializadora="",
                inicio=_fecha(f["inicio"], delimitador),
                fin=_fecha(f["fin"], delimitador),
                emision=_fecha(f["emision"], delimitador) if f.get("emision") else None,
                kwh={p: _entero(f[f"kwh_{p.lower()}"], delimitador) for p in ("P1", "P2", "P3")},
                total=_numero(f["total"], delimitador).quantize(Decimal("0.01")),
                bonificados=_entero(f["kwh_bonificados"], delimitador) if f.get("kwh_bonificados") else None,
                rectificativa=False,
            )
        except (KeyError, ValueError, InvalidOperation):
            malas.append(n)
            continue
        buenas.append((n, factura))
    return buenas, malas, no_reales


# --- cuántas se conservan ----------------------------------------------------------------


def que_no_caben(
    guardados: Iterable[tuple[date, date]], nuevas: Iterable[tuple[date, date]], maximo: int
) -> int:
    """De las facturas nuevas (`inicio`, `fin`), cuántas no quedarían guardadas al introducirlas en orden.

    Lo mismo que hace la conciliación: cada una sustituye a las que se solapan con ella y, si se pasa
    de `maximo`, sale la más antigua."""
    filas = sorted(guardados, key=lambda p: p[1])
    nuevas = sorted(set(nuevas))
    for inicio, fin in nuevas:
        filas = [p for p in filas if p[1] <= inicio or p[0] >= fin]
        filas.append((inicio, fin))
        filas = sorted(filas, key=lambda p: p[1])[-maximo:]
    # Una nueva sustituida por otra nueva (rectificativa) no se ha perdido por antigua.
    mas_antigua = filas[0][0] if filas else None
    return sum(1 for p in nuevas if p not in filas and mas_antigua is not None and p[1] <= mas_antigua)
