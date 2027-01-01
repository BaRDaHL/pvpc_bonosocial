"""Flujo de las subentradas «Resumen por notificación» (DISENO §8.3): una por destino.

El destino es cualquier entidad `notify`. Si es un chat de Telegram (`telegram_bot`), el
mensaje se manda con `telegram_bot.send_message` en Markdown y el ID del chat sale de la
configuración del bot: el usuario no lo escribe.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigSubentryFlow, SubentryFlowResult
from homeassistant.data_entry_flow import section
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    COLORES_VALLE,
    CONF_COLOR_VALLE,
    CONF_DESTINO,
    CONF_DURACION_FRANJA,
    CONF_FORMATO_TABLA,
    CONF_FRANJAS_HOY,
    CONF_FRANJAS_MANANA,
    CONF_HOY_ACTIVO,
    CONF_HOY_HORA,
    CONF_INCLUIR_CONSUMO,
    CONF_INCLUIR_FACTURA,
    CONF_MANANA_ACTIVO,
    CONF_MANANA_HORA,
    CONF_MOSTRAR_PERIODO,
    CONF_RESTO_HOY,
    CONF_SUMINISTRO,
    SUBENTRY_SUMINISTRO,
)
from .resumen import FORMATOS_TABLA
from .validacion import (
    HoraConAviso,
    NumeroConAviso,
    aplanar,
    errores_de_rango,
    errores_en_secciones,
    hora_valida,
)

POR_DEFECTO: dict[str, Any] = {
    CONF_HOY_ACTIVO: True,
    CONF_HOY_HORA: "07:00:00",
    CONF_MANANA_ACTIVO: True,
    CONF_MANANA_HORA: "21:05:00",
    CONF_FRANJAS_HOY: 4,
    CONF_FRANJAS_MANANA: 3,
    CONF_DURACION_FRANJA: 3,
    CONF_INCLUIR_CONSUMO: True,
    CONF_INCLUIR_FACTURA: False,
    CONF_COLOR_VALLE: "laborables",
    CONF_MOSTRAR_PERIODO: True,
    CONF_FORMATO_TABLA: "barras",
    CONF_RESTO_HOY: True,
}


_FRANJAS = NumeroConAviso("rango_franjas", min=0, max=6, step=1)
_RANGOS = {
    CONF_FRANJAS_HOY: _FRANJAS,
    CONF_FRANJAS_MANANA: _FRANJAS,
    CONF_DURACION_FRANJA: NumeroConAviso("rango_duracion", min=1, max=6, step=1),
}


def _desplegable(opciones: Any, clave: str) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(options=list(opciones), translation_key=clave, mode=SelectSelectorMode.DROPDOWN)
    )


# Secciones plegables del formulario. HA devuelve sus campos anidados: al guardar se aplanan, y los
# datos de la subentrada siguen teniendo las claves de siempre.
SECCIONES: dict[str, tuple[str, ...]] = {
    "cuando": (CONF_HOY_ACTIVO, CONF_HOY_HORA, CONF_MANANA_ACTIVO, CONF_MANANA_HORA),
    "contenido": (
        CONF_FRANJAS_HOY,
        CONF_FRANJAS_MANANA,
        CONF_DURACION_FRANJA,
        CONF_INCLUIR_CONSUMO,
        CONF_INCLUIR_FACTURA,
        CONF_RESTO_HOY,
    ),
    "aspecto": (CONF_FORMATO_TABLA, CONF_MOSTRAR_PERIODO, CONF_COLOR_VALLE),
}


class ResumenSubentryFlow(ConfigSubentryFlow):
    """Añadir o cambiar un resumen de precios por notificación."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        return await self._formulario("user", user_input, dict(POR_DEFECTO))

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        actual = {**POR_DEFECTO, **self._get_reconfigure_subentry().data}
        return await self._formulario("reconfigure", user_input, actual)

    async def _formulario(
        self, step_id: str, user_input: dict[str, Any] | None, actual: dict[str, Any]
    ) -> SubentryFlowResult:
        suministros = {
            sid: sub.title
            for sid, sub in self._get_entry().subentries.items()
            if sub.subentry_type == SUBENTRY_SUMINISTRO
        }
        errores: dict[str, str] = {}
        if user_input is not None:
            user_input = aplanar(user_input, SECCIONES)
            errores = errores_de_rango(user_input, _RANGOS)
            errores.update(
                {
                    clave: "hora_no_valida"
                    for clave in (CONF_HOY_HORA, CONF_MANANA_HORA)
                    if clave in user_input and not hora_valida(user_input[clave])
                }
            )
            actual = {**actual, **user_input}
        if user_input is not None and not errores:
            datos = {**POR_DEFECTO, **user_input}
            for clave in (CONF_FRANJAS_HOY, CONF_FRANJAS_MANANA, CONF_DURACION_FRANJA):
                datos[clave] = int(datos[clave])
            if datos.get(CONF_SUMINISTRO) not in suministros:
                datos[CONF_SUMINISTRO] = None
            titulo = self._titulo(datos[CONF_DESTINO])
            if step_id == "reconfigure":
                return self.async_update_and_abort(
                    self._get_entry(), self._get_reconfigure_subentry(), title=titulo, data=datos
                )
            return self.async_create_entry(title=titulo, data=datos)

        campos: dict[Any, Any] = {
            vol.Required(CONF_DESTINO, description={"suggested_value": actual.get(CONF_DESTINO)}): (
                EntitySelector(EntitySelectorConfig(domain="notify"))
            ),
        }
        if suministros:
            campos[
                vol.Optional(
                    CONF_SUMINISTRO,
                    description={"suggested_value": actual.get(CONF_SUMINISTRO) or next(iter(suministros))},
                )
            ] = SelectSelector(
                SelectSelectorConfig(
                    options=[SelectOptionDict(value=k, label=v) for k, v in suministros.items()],
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
        selectores: dict[str, Any] = {
            CONF_HOY_ACTIVO: BooleanSelector(),
            CONF_HOY_HORA: HoraConAviso(),
            CONF_MANANA_ACTIVO: BooleanSelector(),
            CONF_MANANA_HORA: HoraConAviso(),
            **_RANGOS,
            CONF_INCLUIR_CONSUMO: BooleanSelector(),
            CONF_INCLUIR_FACTURA: BooleanSelector(),
            CONF_RESTO_HOY: BooleanSelector(),
            CONF_FORMATO_TABLA: _desplegable(FORMATOS_TABLA, CONF_FORMATO_TABLA),
            CONF_MOSTRAR_PERIODO: BooleanSelector(),
            CONF_COLOR_VALLE: _desplegable(COLORES_VALLE, "color_valle"),
        }
        errores = errores_en_secciones(errores, SECCIONES)
        for seccion, claves in SECCIONES.items():
            # Abierta la de las horas y cualquiera con un error; las demás, plegadas.
            abierta = seccion == "cuando" or seccion in errores
            campos[vol.Required(seccion)] = section(
                vol.Schema({vol.Required(c, default=actual[c]): selectores[c] for c in claves}),
                {"collapsed": not abierta},
            )
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema(campos), errors=errores)

    def _titulo(self, destino: str) -> str:
        estado = self.hass.states.get(destino)
        if estado is not None and estado.name:
            return str(estado.name)
        entrada = er.async_get(self.hass).async_get(destino)
        return (entrada and (entrada.name or entrada.original_name)) or destino
