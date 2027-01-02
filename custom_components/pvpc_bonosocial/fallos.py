"""El detalle de los fallos de Datadis y de la CNMC, en el idioma de Home Assistant.

Se guarda siempre como sale del código (en español): de ese texto depende cuándo se reintenta («429»,
«HTTP 400») y así vale también lo guardado por versiones anteriores. Aquí solo se traduce al enseñarlo
en los atributos de los sensores. Lo que contesta la distribuidora, la CNMC o la red va tal cual.
"""

from __future__ import annotations

import re
from typing import Any

# (patrón del texto guardado, {idioma: traducción con los grupos del patrón}).
_FALLOS: tuple[tuple[re.Pattern[str], dict[str, str]], ...] = tuple(
    (re.compile(patron, re.S), textos)
    for patron, textos in (
        (
            r"Usuario o contraseña de Datadis incorrectos",
            {
                "en": "Wrong Datadis user or password",
                "ca": "Usuari o contrasenya de Datadis incorrectes",
                "gl": "Usuario ou contrasinal de Datadis incorrectos",
                "eu": "Datadiseko erabiltzailea edo pasahitza ez da zuzena",
            },
        ),
        (
            r"Token de Datadis rechazado",
            {
                "en": "Datadis rejected the token",
                "ca": "Datadis ha rebutjat el token",
                "gl": "Datadis rexeitou o token",
                "eu": "Datadisek tokena baztertu du",
            },
        ),
        (
            r"Login: (.*)",
            {
                "en": "Login: {0}",
                "ca": "Inici de sessió: {0}",
                "gl": "Inicio de sesión: {0}",
                "eu": "Saio-hasiera: {0}",
            },
        ),
        (
            r"Curva: respuesta inesperada «(.*)»",
            {
                "en": "Load curve: unexpected response “{0}”",
                "ca": "Corba: resposta inesperada «{0}»",
                "gl": "Curva: resposta inesperada «{0}»",
                "eu": "Kurba: ustekabeko erantzuna «{0}»",
            },
        ),
        (
            r"Curva: (HTTP \d+)",
            {"en": "Load curve: {0}", "ca": "Corba: {0}", "gl": "Curva: {0}", "eu": "Kurba: {0}"},
        ),
        (
            r"Factura: (HTTP \d+)",
            {"en": "Bill: {0}", "ca": "Factura: {0}", "gl": "Factura: {0}", "eu": "Faktura: {0}"},
        ),
        (
            r"La respuesta no trae el total de la factura",
            {
                "en": "The response does not include the bill total",
                "ca": "La resposta no porta el total de la factura",
                "gl": "A resposta non trae o total da factura",
                "eu": "Erantzunak ez dakar fakturaren guztizkoa",
            },
        ),
        (
            r"Hace falta más de un día de consumo",
            {
                "en": "More than one day of consumption is needed",
                "ca": "Cal més d'un dia de consum",
                "gl": "Fai falta máis dun día de consumo",
                "eu": "Egun bat baino gehiagoko kontsumoa behar da",
            },
        ),
        (
            r"La curva se sale del periodo de la factura",
            {
                "en": "The load curve goes beyond the bill period",
                "ca": "La corba surt del període de la factura",
                "gl": "A curva sae do período da factura",
                "eu": "Kurba fakturaren alditik kanpo dago",
            },
        ),
        (
            r"La respuesta no es JSON",
            {
                "en": "The response is not JSON",
                "ca": "La resposta no és JSON",
                "gl": "A resposta non é JSON",
                "eu": "Erantzuna ez da JSON",
            },
        ),
        (
            r"Formato inesperado( \(\w+\))?",
            {
                "en": "Unexpected format{0}",
                "ca": "Format inesperat{0}",
                "gl": "Formato inesperado{0}",
                "eu": "Ustekabeko formatua{0}",
            },
        ),
    )
)


def texto_fallo(guardado: str | None, idioma: str) -> str | None:
    """El detalle guardado (uno o varios separados por «; »), en el idioma. Lo desconocido, tal cual."""
    if not guardado or idioma == "es":
        return guardado
    return "; ".join(_uno(trozo, idioma) for trozo in guardado.split("; "))


def _uno(texto: str, idioma: str) -> str:
    for patron, textos in _FALLOS:
        if (m := patron.fullmatch(texto)) and idioma in textos:
            return textos[idioma].format(*(g or "" for g in m.groups()))
    return texto


def sin_url(exc: BaseException) -> str:
    """El texto de un fallo de red sin direcciones: la de una consulta lleva datos del suministro."""
    return re.sub(r"(?:https?://|/)[^\s'\"]+", "…", str(exc))


# CUPS: ES + 16 dígitos + 2 letras de control, a veces con 2 caracteres más (punto frontera).
_CUPS = re.compile(r"ES\d{16}[A-Z]{2}(?:\d[A-Z])?", re.IGNORECASE)


def sin_cups(texto: Any) -> Any:
    """Tapa los CUPS de un texto (los avisos de la distribuidora pueden traerlo)."""
    return _CUPS.sub("**REDACTED**", texto) if isinstance(texto, str) else texto
