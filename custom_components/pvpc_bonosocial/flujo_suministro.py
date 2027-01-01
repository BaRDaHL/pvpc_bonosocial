"""Flujo de las subentradas «Suministro» (DISENO §2.1): alta, reconfiguración y factura real.

El alta pregunta de dónde sale el consumo (v1.4): un medidor de HA (sus estadísticas horarias),
Datadis (la curva oficial de una cuenta de Datadis de la integración, que se puede crear en el mismo
flujo), las dos cosas (Datadis como dato oficial y el medidor para lo reciente), ninguna (solo
facturas: previsión aproximada) o, como opción avanzada, una estadística externa (`dominio:objeto`).

«Reconfigurar» abre un menú con seis bloques, de más a menos uso: añadir una factura real (a mano o
leyendo el PDF de la Comercializadora Regulada, Gas & Power), comparar tarifas y CNMC, facturas
guardadas y en curso, contrato y bono social, fuente del consumo y ajustes del periodo. Cada bloque
guarda al enviar y solo toca lo suyo. El alta pide contrato, fuente y periodo; lo demás empieza con
sus valores de serie.
"""

from __future__ import annotations

import io
import logging
import os
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigSubentry, ConfigSubentryFlow, SubentryFlowResult
from homeassistant.const import CONF_NAME, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import section
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    DateSelector,
    EntitySelector,
    EntitySelectorConfig,
    FileSelector,
    FileSelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    StatisticSelector,
    StatisticSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_TARIFF,
    CAMPOS_CONTRATO,
    CONF_ALQUILER,
    CONF_ARRASTRE_INICIAL,
    CONF_BONO,
    CONF_CATEGORIA,
    CONF_CODIGO_POSTAL,
    CONF_COMPARADOR_DESTINO,
    CONF_COMPARADOR_ENVIO,
    CONF_COMPARADOR_FORMATO,
    CONF_COMPARADOR_UMBRAL,
    CONF_COMPARAR_FIN_MES,
    CONF_COMPARAR_MENSUAL,
    CONF_CONSERVAR,
    CONF_CONTRATOS_ANTERIORES,
    CONF_DATADIS_CLAVE,
    CONF_DATADIS_CUENTA,
    CONF_DATADIS_USUARIO,
    CONF_DIAS_EMISION,
    CONF_FACTURA_EN_CURSO,
    CONF_FIN_ULTIMA_FACTURA,
    CONF_FUENTE,
    CONF_FUENTE_OFICIAL,
    CONF_FUENTE_REGISTRO,
    CONF_IDS_HEREDADOS,
    CONF_POTENCIA_P1,
    CONF_POTENCIA_P2,
    CONF_SEGUNDA_OPINION,
    CONF_SHELLY_CANAL,
    CONF_SHELLY_FRECUENCIA,
    CONF_SHELLY_IP,
    CONF_TIPO_FUENTE,
    DEFAULT_ALQUILER,
    DEFAULT_DIAS_EMISION,
    DEFAULT_EN_CURSO,
    ENVIOS_COMPARADOR,
    FORMATOS_COMPARADOR,
    FRECUENCIAS_SHELLY,
    FUENTE_AMBOS,
    FUENTE_DATADIS,
    FUENTE_ESTADISTICA,
    FUENTE_NINGUNA,
    FUENTE_SENSOR,
    MAX_CONSERVAR,
    MIN_CONSERVAR,
    MODOS_EN_CURSO,
    SUBENTRY_DATADIS,
    SUBENTRY_SUMINISTRO,
    TIPOS_FUENTE,
)
from .cuenta_datadis import estadistica_de
from .engine import LIMITES_ANUALES_KWH, Bono
from .estadistica import id_estadistica
from .exportacion import MAX_BYTES_CSV, CsvNoReconocido, leer_csv
from .factura_pdf import DatosFactura, FacturaNoReconocida, leer_factura
from .facturacion import FacturaFutura
from .flujo_datadis import async_probar, cups_configurados, datos_cuenta
from .helpers import TERRITORIO_PENINSULA, config_entrada, territorio
from .idiomas import idioma
from .prices.aiopvpc.const import REFERENCE_TZ
from .validacion import (
    MAX_KWH_FACTURA,
    MAX_TOTAL_FACTURA,
    NumeroConAviso,
    aplanar,
    errores_de_rango,
    errores_en_secciones,
    errores_factura,
)

_LOGGER = logging.getLogger(__name__)

UNIDADES_ENERGIA = {UnitOfEnergy.WATT_HOUR, UnitOfEnergy.KILO_WATT_HOUR, UnitOfEnergy.MEGA_WATT_HOUR}
STATE_CLASSES_ENERGIA = {"total", "total_increasing"}
NOMBRE_POR_DEFECTO = "Suministro"


_POTENCIA = NumeroConAviso("rango_potencia", min=0.1, max=15, step=0.001, unit_of_measurement="kW")
_RANGOS = {
    CONF_POTENCIA_P1: _POTENCIA,
    CONF_POTENCIA_P2: _POTENCIA,
    CONF_DIAS_EMISION: NumeroConAviso("rango_dias_emision", min=0, max=30, step=1),
    CONF_ARRASTRE_INICIAL: NumeroConAviso("rango_arrastre", min=0, max=5000, step=1),
    CONF_ALQUILER: NumeroConAviso("rango_alquiler", min=0, max=5, step=0.01, unit_of_measurement="€"),
    CONF_COMPARADOR_UMBRAL: NumeroConAviso("rango_umbral", min=0, max=5000, step=1, unit_of_measurement="€"),
    CONF_CONSERVAR: NumeroConAviso("rango_conservar", min=MIN_CONSERVAR, max=MAX_CONSERVAR, step=1),
}
# Bloques del menú «Reconfigurar», de más a menos uso.
BLOQUES = ["factura_real", "comparativa", "facturas", "contrato", "consumo", "periodo"]
# Sección plegable del bloque «comparativa» (HA devuelve sus campos anidados: validacion.aplanar).
SECCION_ENVIO = "envio"
_CAMPOS_ENVIO = (
    CONF_COMPARADOR_DESTINO,
    CONF_COMPARADOR_ENVIO,
    CONF_COMPARADOR_UMBRAL,
    CONF_COMPARADOR_FORMATO,
)
# Lo que el alta no pregunta: se cambia después en su bloque.
_DE_SERIE: dict[str, Any] = {
    CONF_CODIGO_POSTAL: None,
    CONF_COMPARAR_MENSUAL: False,
    CONF_COMPARAR_FIN_MES: False,
    CONF_SEGUNDA_OPINION: False,
    CONF_COMPARADOR_DESTINO: None,
    CONF_COMPARADOR_ENVIO: "siempre",
    CONF_COMPARADOR_UMBRAL: 0.0,
    CONF_COMPARADOR_FORMATO: "completo",
}
_KWH_FACTURA = NumeroConAviso("rango_kwh", min=0, max=MAX_KWH_FACTURA, step=1, unit_of_measurement="kWh")
_RANGOS_FACTURA_REAL = {
    "kwh_p1": _KWH_FACTURA,
    "kwh_p2": _KWH_FACTURA,
    "kwh_p3": _KWH_FACTURA,
    "kwh_bonificados": _KWH_FACTURA,
    "total": NumeroConAviso("rango_total", min=0, max=MAX_TOTAL_FACTURA, step=0.01, unit_of_measurement="€"),
}


def _select(opciones: list[str], clave: str) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(options=opciones, translation_key=clave, mode=SelectSelectorMode.DROPDOWN)
    )


def fuente_en_uso(datos_suministros: list[dict[str, Any]], tipo: str, fuente: str) -> bool:
    """Otro suministro ya usa esa fuente (un medidor cuenta igual con «sensor» que con «ambos»)."""
    con_medidor = (FUENTE_SENSOR, FUENTE_AMBOS)
    tipos = con_medidor if tipo in con_medidor else (tipo,)
    return any(d.get(CONF_TIPO_FUENTE) in tipos and d.get(CONF_FUENTE) == fuente for d in datos_suministros)


def selector_fuente(tipo: str) -> Any:
    """Selector del paso «fuente»: un sensor de energía (medidor) o una estadística externa."""
    if tipo in (FUENTE_SENSOR, FUENTE_AMBOS):
        return EntitySelector(EntitySelectorConfig(domain="sensor", device_class="energy"))
    return StatisticSelector(StatisticSelectorConfig())


def validar_fuente(
    hass: HomeAssistant, entry: ConfigEntry, tipo: str, fuente: str | None, excluir: str | None = None
) -> str | None:
    """Error del campo «fuente» (o None si vale). `excluir`: el suministro que se está cambiando."""
    if not fuente:
        return "obligatorio"
    otros = [dict(s.data) for sid, s in entry.subentries.items() if sid != excluir]
    if fuente_en_uso(otros, tipo, fuente):
        return "fuente_en_uso"
    if tipo == FUENTE_ESTADISTICA:
        # Las estadísticas de entidades (sensor.x) se eligen como sensor.
        if fuente_en_uso(otros, FUENTE_DATADIS, fuente):
            return "fuente_en_uso"
        return None if ":" in fuente else "estadistica_no_externa"
    estado = hass.states.get(fuente)
    if estado is None:
        return "fuente_no_encontrada"
    if (
        estado.attributes.get("device_class") != "energy"
        or estado.attributes.get("unit_of_measurement") not in UNIDADES_ENERGIA
        or estado.attributes.get("state_class") not in STATE_CLASSES_ENERGIA
    ):
        return "fuente_no_energia"
    return None


def poner_fuente(hass: HomeAssistant, datos: dict[str, Any], tipo: str, fuente: str) -> None:
    """Guarda la fuente en los datos del suministro; un medidor, también con su UUID del registro."""
    datos[CONF_FUENTE] = fuente
    if tipo in (FUENTE_SENSOR, FUENTE_AMBOS):
        # El UUID del registro sigue a la entidad si se renombra (fuentes.py).
        entidad = er.async_get(hass).async_get(fuente)
        if entidad is not None:
            datos[CONF_FUENTE_REGISTRO] = entidad.id
        else:  # sin entrada en el registro (p. ej. un sensor de YAML sin unique_id)
            datos.pop(CONF_FUENTE_REGISTRO, None)


class SuministroSubentryFlow(ConfigSubentryFlow):
    """Añadir o reconfigurar un suministro."""

    def __init__(self) -> None:
        self._datos: dict[str, Any] = {}
        self._titulo: str = NOMBRE_POR_DEFECTO
        self._leida: DatosFactura | None = None
        self._lote: Subida | None = None
        self._hecha: tuple[date, date] | None = None
        self._hecha_guardada = True
        # Lo tecleado en «facturas» mientras se confirma que se borren las facturas más antiguas.
        self._por_confirmar: dict[str, Any] | None = None
        # Cuenta de Datadis nueva que se crea con el suministro (título, datos) y lo que hace falta
        # para elegir el CUPS si la cuenta tiene varios.
        self._cuenta_nueva: tuple[str, dict[str, Any]] | None = None
        self._credenciales: dict[str, Any] = {}
        self._cups: list[dict[str, Any]] = []

    # --- entradas -------------------------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        entry = self._get_entry()
        lugar = territorio(config_entrada(entry)[ATTR_TARIFF], self.hass.config.time_zone)
        if lugar != TERRITORIO_PENINSULA:
            # La factura solo está hecha para la Península y Baleares (helpers.territorio).
            return self.async_abort(reason=f"no_soportado_{lugar}")
        return await self._paso_contrato("user", user_input)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        return self.async_show_menu(step_id="reconfigure", menu_options=BLOQUES)

    def _cargar(self) -> None:
        """Al abrir un bloque del menú: los datos guardados, de los que solo se cambiará lo suyo."""
        if self._reconfigurando and not self._datos:
            subentrada = self._get_reconfigure_subentry()
            self._datos = dict(subentrada.data)
            self._titulo = subentrada.title

    def _nombre_en_uso(self, nombre: str) -> bool:
        """La estadística de coste sale del nombre al crear el suministro: dos iguales se pisarían las
        horas en el panel de Energía. Compara la estadística, no el texto («Casa 1» y «casa-1» chocan).
        Al reconfigurar no hace falta: la estadística ya está fijada y renombrar no la cambia.
        """
        estadistica = id_estadistica(nombre.strip() or NOMBRE_POR_DEFECTO)
        entrada = self._get_entry()
        usadas = {
            id_estadistica(s.title)
            for s in entrada.subentries.values()
            if s.subentry_type == SUBENTRY_SUMINISTRO
        }
        suministros = getattr(getattr(entrada, "runtime_data", None), "suministros", {})
        usadas.update(f.estadistica_id for f in suministros.values())
        return estadistica in usadas

    def _contrato_cambiado(self) -> bool:
        original = self._get_reconfigure_subentry().data
        return any(original.get(c) != self._datos.get(c) for c in CAMPOS_CONTRATO)

    async def async_step_cambio_contrato(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Desde qué día rige el contrato nuevo (vacío: es una corrección y vale para todo)."""
        errores: dict[str, str] = {}
        if user_input is not None:
            desde = user_input.get("vigente_desde")
            if desde and date.fromisoformat(desde) > dt_util.now().date():
                errores["vigente_desde"] = "fecha_futura"
            else:
                if desde:
                    original = self._get_reconfigure_subentry().data
                    hasta = (date.fromisoformat(desde) - timedelta(days=1)).isoformat()
                    anteriores = [
                        c for c in original.get(CONF_CONTRATOS_ANTERIORES) or [] if c["hasta"] < hasta
                    ]
                    anteriores.append({"hasta": hasta, **{c: original.get(c) for c in CAMPOS_CONTRATO}})
                    self._datos[CONF_CONTRATOS_ANTERIORES] = anteriores
                return self._guardar()
        # Sin fecha propuesta: el selector de fecha no se puede vaciar, y vacío significa «corrección».
        sugerida = (user_input or {}).get("vigente_desde")
        esquema = vol.Schema(
            {vol.Optional("vigente_desde", description={"suggested_value": sugerida}): DateSelector()}
        )
        return self.async_show_form(step_id="cambio_contrato", data_schema=esquema, errors=errores)

    @property
    def _reconfigurando(self) -> bool:
        return self.source == "reconfigure"

    # --- pasos ----------------------------------------------------------------------

    async def async_step_contrato(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Bloque «Contrato y bono social»."""
        self._cargar()
        return await self._paso_contrato("contrato", user_input)

    async def _paso_contrato(self, step_id: str, user_input: dict[str, Any] | None) -> SubentryFlowResult:
        """El contrato; en el alta, además, el nombre y de dónde sale el consumo."""
        errores: dict[str, str] = {}
        if user_input is not None:
            bono = user_input[CONF_BONO]
            categoria = user_input.get(CONF_CATEGORIA)
            errores = errores_de_rango(user_input, _RANGOS)
            if bono != Bono.NINGUNO and not categoria:
                errores[CONF_CATEGORIA] = "categoria_requerida"
            if not self._reconfigurando and self._nombre_en_uso(user_input[CONF_NAME]):
                errores[CONF_NAME] = "nombre_en_uso"
            if not errores:
                self._datos.update(
                    {
                        CONF_POTENCIA_P1: float(user_input[CONF_POTENCIA_P1]),
                        CONF_POTENCIA_P2: float(user_input[CONF_POTENCIA_P2]),
                        CONF_BONO: bono,
                        CONF_CATEGORIA: categoria if bono != Bono.NINGUNO else None,
                        CONF_ALQUILER: float(user_input[CONF_ALQUILER]),
                    }
                )
                if not self._reconfigurando:
                    self._titulo = user_input[CONF_NAME].strip() or NOMBRE_POR_DEFECTO
                    self._datos[CONF_TIPO_FUENTE] = user_input[CONF_TIPO_FUENTE]
                    return await self.async_step_fuente()
                if self._contrato_cambiado():
                    return await self.async_step_cambio_contrato()
                return self._guardar()

        actual = {**self._datos, **(user_input or {})}
        campos: dict[Any, Any] = {}
        if not self._reconfigurando:
            campos[vol.Required(CONF_NAME, default=actual.get(CONF_NAME, NOMBRE_POR_DEFECTO))] = str
        campos |= {
            vol.Required(CONF_POTENCIA_P1, default=actual.get(CONF_POTENCIA_P1, 4.6)): _POTENCIA,
            vol.Required(CONF_POTENCIA_P2, default=actual.get(CONF_POTENCIA_P2, 4.6)): _POTENCIA,
            vol.Required(CONF_BONO, default=actual.get(CONF_BONO, Bono.NINGUNO.value)): _select(
                [b.value for b in Bono], "bono"
            ),
            vol.Optional(
                CONF_CATEGORIA,
                description={"suggested_value": actual.get(CONF_CATEGORIA)},
            ): _select(list(LIMITES_ANUALES_KWH), "categoria"),
            vol.Required(CONF_ALQUILER, default=actual.get(CONF_ALQUILER, DEFAULT_ALQUILER)): _RANGOS[
                CONF_ALQUILER
            ],
        }
        if not self._reconfigurando:
            campos |= self._campo_tipo_fuente(actual)
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema(campos), errors=errores)

    @staticmethod
    def _campo_tipo_fuente(actual: dict[str, Any]) -> dict[Any, Any]:
        return {
            vol.Required(CONF_TIPO_FUENTE, default=actual.get(CONF_TIPO_FUENTE, FUENTE_SENSOR)): _select(
                list(TIPOS_FUENTE), "tipo_fuente"
            )
        }

    async def async_step_consumo(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Bloque «Fuente del consumo»: qué datos hay; el medidor, Datadis o el Shelly, si hacen falta."""
        self._cargar()
        if user_input is not None:
            self._datos[CONF_TIPO_FUENTE] = user_input[CONF_TIPO_FUENTE]
            return await self.async_step_fuente()
        return self.async_show_form(
            step_id="consumo", data_schema=vol.Schema(self._campo_tipo_fuente(self._datos))
        )

    async def _tras_la_fuente(self) -> SubentryFlowResult:
        """Con la fuente elegida: al reconfigurar se guarda; en el alta falta el periodo."""
        if self._reconfigurando:
            return self._guardar()
        return await self.async_step_periodo()

    def _sin_shelly(self) -> None:
        self._datos.update({CONF_SHELLY_IP: None, CONF_SHELLY_FRECUENCIA: "desactivada"})

    def _puede_ser_shelly(self, fuente: str) -> bool:
        """El paso de la memoria del Shelly EM solo tiene sentido con un Shelly. Cualquier otro medidor de
        energía (Emporia, IoTaWatt, lector P1, pinza Zigbee, utility_meter…) funciona igual sin él. Si no
        se sabe (entidad sin registro, p. ej. de YAML), se ofrece, como antes."""
        if self._datos.get(CONF_SHELLY_IP):
            return True
        entidad = er.async_get(self.hass).async_get(fuente)
        return entidad is None or entidad.platform == "shelly" or "shelly" in fuente.lower()

    async def _comprobacion_o_fin(self) -> SubentryFlowResult:
        if self._puede_ser_shelly(self._datos[CONF_FUENTE]):
            return await self.async_step_comprobacion()
        self._sin_shelly()
        return await self._tras_la_fuente()

    async def async_step_fuente(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        tipo = self._datos[CONF_TIPO_FUENTE]
        if tipo != FUENTE_AMBOS:
            self._datos.pop(CONF_FUENTE_OFICIAL, None)
        if tipo not in (FUENTE_DATADIS, FUENTE_AMBOS):
            self._datos.pop(CONF_DATADIS_CUENTA, None)
        if tipo not in (FUENTE_SENSOR, FUENTE_AMBOS):
            self._datos.pop(CONF_FUENTE_REGISTRO, None)
        if tipo == FUENTE_NINGUNA:  # solo facturas: ni medidor ni Datadis
            self._datos[CONF_FUENTE] = None
            self._sin_shelly()
            return await self._tras_la_fuente()
        if tipo == FUENTE_DATADIS:
            return await self.async_step_datadis()
        errores: dict[str, str] = {}
        if user_input is not None:
            fuente = user_input.get(CONF_FUENTE)
            if error := self._validar_fuente(tipo, fuente):
                errores[CONF_FUENTE] = error
            else:
                poner_fuente(self.hass, self._datos, tipo, fuente)
                if tipo == FUENTE_SENSOR:
                    return await self._comprobacion_o_fin()
                if tipo == FUENTE_AMBOS:
                    return await self.async_step_datadis()
                self._sin_shelly()
                return await self._tras_la_fuente()

        actual = (user_input or {}).get(CONF_FUENTE, self._datos.get(CONF_FUENTE))
        # El frontend no sabe dar valor inicial a un selector de estadística obligatorio: con
        # vol.Required y sin valor pinta un formulario vacío. Lo obligatorio se comprueba arriba.
        esquema = vol.Schema(
            {vol.Optional(CONF_FUENTE, description={"suggested_value": actual}): selector_fuente(tipo)}
        )
        return self.async_show_form(step_id="fuente", data_schema=esquema, errors=errores)

    # --- Datadis (fuente «datadis» o «ambos») -------------------------------------------

    def _cuentas_datadis(self) -> dict[str, ConfigSubentry]:
        return {
            sid: s for sid, s in self._get_entry().subentries.items() if s.subentry_type == SUBENTRY_DATADIS
        }

    async def async_step_datadis(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Qué cuenta de Datadis da la curva: una que ya existe o una nueva (se crea con el suministro)."""
        cuentas = self._cuentas_datadis()
        if not cuentas:
            return await self.async_step_datadis_nueva()
        errores: dict[str, str] = {}
        if user_input is not None:
            elegida = user_input["cuenta"]
            if elegida == "nueva":
                return await self.async_step_datadis_nueva()
            if elegida in cuentas:
                estadistica = estadistica_de(cuentas[elegida])
                if self._datos[CONF_TIPO_FUENTE] == FUENTE_DATADIS and self._validar_fuente(
                    FUENTE_ESTADISTICA, estadistica
                ):
                    errores["cuenta"] = "fuente_en_uso"
                else:
                    self._cuenta_nueva = None
                    return await self._usar_datadis(elegida, estadistica)
        opciones = [
            SelectOptionDict(value=sid, label=f"{s.title} ({estadistica_de(s)})")
            for sid, s in cuentas.items()
        ]
        opciones.append(SelectOptionDict(value="nueva", label="+"))
        actual = self._datos.get(CONF_DATADIS_CUENTA)
        esquema = vol.Schema(
            {
                vol.Required(
                    "cuenta", default=actual if actual in cuentas else next(iter(cuentas))
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=opciones, mode=SelectSelectorMode.LIST, translation_key="cuenta"
                    )
                )
            }
        )
        return self.async_show_form(step_id="datadis", data_schema=esquema, errors=errores)

    async def async_step_datadis_nueva(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Usuario y contraseña de datadis.es: la cuenta se crea al terminar el alta del suministro."""
        errores: dict[str, str] = {}
        if user_input is not None:
            usuario = user_input[CONF_DATADIS_USUARIO].strip().upper()
            suministros, error = await async_probar(self.hass, usuario, user_input[CONF_DATADIS_CLAVE])
            if error:
                errores["base"] = error
            elif not suministros:
                errores["base"] = "sin_suministros"
            else:
                self._credenciales = {
                    CONF_DATADIS_USUARIO: usuario,
                    CONF_DATADIS_CLAVE: user_input[CONF_DATADIS_CLAVE],
                }
                self._cups = [s for s in suministros if s.get("cups")]
                if len(self._cups) == 1:
                    return await self._usar_cups(self._cups[0])
                return await self.async_step_datadis_cups()
        esquema = vol.Schema(
            {
                vol.Required(
                    CONF_DATADIS_USUARIO, default=(user_input or {}).get(CONF_DATADIS_USUARIO, "")
                ): TextSelector(),
                vol.Required(CONF_DATADIS_CLAVE): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
            }
        )
        return self.async_show_form(step_id="datadis_nueva", data_schema=esquema, errors=errores)

    async def async_step_datadis_cups(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            return await self._usar_cups(next(s for s in self._cups if s["cups"] == user_input["cups"]))
        opciones = [
            SelectOptionDict(
                value=s["cups"],
                label=" · ".join(
                    str(x) for x in (s["cups"], s.get("municipality"), s.get("distributor")) if x
                ),
            )
            for s in self._cups
        ]
        esquema = vol.Schema(
            {
                vol.Required("cups"): SelectSelector(
                    SelectSelectorConfig(options=opciones, mode=SelectSelectorMode.LIST)
                )
            }
        )
        return self.async_show_form(step_id="datadis_cups", data_schema=esquema)

    async def _usar_cups(self, suministro: dict[str, Any]) -> SubentryFlowResult:
        ya = cups_configurados(self._get_entry()).get(suministro.get("cups"))
        if ya is not None:  # ese CUPS ya tiene cuenta: se usa la que hay
            self._cuenta_nueva = None
            return await self._usar_datadis(ya, estadistica_de(self._get_entry().subentries[ya]))
        self._cuenta_nueva = datos_cuenta(self._credenciales, suministro)
        return await self._usar_datadis(None, self._cuenta_nueva[1]["estadistica"])

    async def _usar_datadis(self, cuenta: str | None, estadistica: str) -> SubentryFlowResult:
        """Enlaza el suministro con la estadística de la cuenta (la cuenta nueva se crea al final)."""
        self._datos[CONF_DATADIS_CUENTA] = cuenta
        if self._datos[CONF_TIPO_FUENTE] == FUENTE_AMBOS:
            self._datos[CONF_FUENTE_OFICIAL] = estadistica
            return await self._comprobacion_o_fin()
        self._datos[CONF_FUENTE] = estadistica
        self._sin_shelly()
        return await self._tras_la_fuente()

    def _crear_cuenta_nueva(self) -> None:
        """Crea la cuenta de Datadis elegida en este flujo (si es nueva) y enlaza el suministro con ella."""
        if self._cuenta_nueva is None:
            return
        titulo, datos = self._cuenta_nueva
        cuenta = ConfigSubentry(
            data=MappingProxyType(datos), subentry_type=SUBENTRY_DATADIS, title=titulo, unique_id=None
        )
        self.hass.config_entries.async_add_subentry(self._get_entry(), cuenta)
        self._datos[CONF_DATADIS_CUENTA] = cuenta.subentry_id
        self._cuenta_nueva = None

    async def async_step_comprobacion(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Opcional: comprobar el consumo de HA con la memoria de un Shelly EM."""
        if user_input is not None:
            ip = (user_input.get(CONF_SHELLY_IP) or "").strip().removeprefix("http://").strip("/")
            self._datos.update(
                {
                    CONF_SHELLY_IP: ip or None,
                    CONF_SHELLY_CANAL: int(user_input.get(CONF_SHELLY_CANAL, "1")) - 1,
                    CONF_SHELLY_FRECUENCIA: user_input[CONF_SHELLY_FRECUENCIA] if ip else "desactivada",
                }
            )
            return await self._tras_la_fuente()
        esquema = vol.Schema(
            {
                vol.Optional(
                    CONF_SHELLY_IP, description={"suggested_value": self._datos.get(CONF_SHELLY_IP)}
                ): str,
                vol.Required(
                    CONF_SHELLY_CANAL, default=str(int(self._datos.get(CONF_SHELLY_CANAL, 0)) + 1)
                ): _select(["1", "2"], "shelly_canal"),
                vol.Required(
                    CONF_SHELLY_FRECUENCIA, default=self._datos.get(CONF_SHELLY_FRECUENCIA, "diaria")
                ): _select(list(FRECUENCIAS_SHELLY), "shelly_frecuencia"),
            }
        )
        return self.async_show_form(step_id="comprobacion", data_schema=esquema)

    def _guardar(self) -> SubentryFlowResult:
        """Fin del alta o de un bloque del menú."""
        self._datos.setdefault(CONF_IDS_HEREDADOS, {})
        self._crear_cuenta_nueva()
        if self._reconfigurando:
            return self.async_update_and_abort(
                self._get_entry(), self._get_reconfigure_subentry(), title=self._titulo, data=self._datos
            )
        return self.async_create_entry(title=self._titulo, data={**_DE_SERIE, **self._datos})

    async def async_step_periodo(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Final del alta y bloque «Ajustes del periodo» (en el bloque, además, el nombre)."""
        self._cargar()
        errores: dict[str, str] = {}
        if user_input is not None:
            errores = errores_de_rango(user_input, _RANGOS)
            if error := self._validar_fin_ultima_factura(user_input.get(CONF_FIN_ULTIMA_FACTURA)):
                errores[CONF_FIN_ULTIMA_FACTURA] = error
        if user_input is not None and not errores:
            fin = user_input.get(CONF_FIN_ULTIMA_FACTURA)
            inicio_antes = self._inicio_periodo_actual()
            nuevo = date.fromisoformat(fin).isoformat() if fin else None
            self._datos.update(
                {
                    CONF_FIN_ULTIMA_FACTURA: nuevo,
                    CONF_DIAS_EMISION: int(user_input[CONF_DIAS_EMISION]),
                    CONF_ARRASTRE_INICIAL: int(user_input.get(CONF_ARRASTRE_INICIAL) or 0),
                }
            )
            if not self._reconfigurando:
                return self._guardar()
            self._titulo = user_input[CONF_NAME].strip() or NOMBRE_POR_DEFECTO
            if not nuevo or nuevo == inicio_antes:
                return self._guardar()
            # Cambia el inicio del periodo en curso: se rehace al recargar y se dice desde cuándo.
            self.hass.config_entries.async_update_subentry(
                self._get_entry(), self._get_reconfigure_subentry(), title=self._titulo, data=self._datos
            )
            return self.async_abort(
                reason="periodo_cambiado",
                description_placeholders={"inicio": _dma(date.fromisoformat(nuevo))},
            )

        # Tras un error siguen en pantalla los valores tecleados, no los guardados.
        actual = {**self._datos, **(user_input or {})}
        fin_sugerido = self._inicio_periodo_actual()
        if user_input is not None:
            fin_sugerido = user_input.get(CONF_FIN_ULTIMA_FACTURA)
        campos: dict[Any, Any] = {
            vol.Optional(CONF_FIN_ULTIMA_FACTURA, description={"suggested_value": fin_sugerido}): (
                DateSelector()
            ),
            vol.Required(
                CONF_DIAS_EMISION, default=actual.get(CONF_DIAS_EMISION, DEFAULT_DIAS_EMISION)
            ): _RANGOS[CONF_DIAS_EMISION],
            vol.Optional(CONF_ARRASTRE_INICIAL, default=int(actual.get(CONF_ARRASTRE_INICIAL) or 0)): _RANGOS[
                CONF_ARRASTRE_INICIAL
            ],
        }
        if self._reconfigurando:
            campos[vol.Required(CONF_NAME, default=actual.get(CONF_NAME, self._titulo))] = str
        return self.async_show_form(step_id="periodo", data_schema=vol.Schema(campos), errors=errores)

    async def async_step_comparativa(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Bloque «Comparar tarifas y CNMC»."""
        self._cargar()
        errores: dict[str, str] = {}
        if user_input is not None:
            user_input = aplanar(user_input, (SECCION_ENVIO,))
            errores = errores_de_rango(user_input, _RANGOS)
            codigo_postal = (user_input.get(CONF_CODIGO_POSTAL) or "").strip()
            if codigo_postal and not (len(codigo_postal) == 5 and codigo_postal.isdigit()):
                errores[CONF_CODIGO_POSTAL] = "codigo_postal_invalido"
            elif not codigo_postal and (
                user_input.get(CONF_COMPARAR_MENSUAL)
                or user_input.get(CONF_COMPARAR_FIN_MES)
                or user_input.get(CONF_SEGUNDA_OPINION)
            ):
                errores[CONF_CODIGO_POSTAL] = "codigo_postal_requerido"
            if not errores:
                self._datos.update(
                    {
                        CONF_CODIGO_POSTAL: codigo_postal or None,
                        CONF_COMPARAR_MENSUAL: bool(user_input.get(CONF_COMPARAR_MENSUAL)),
                        CONF_COMPARAR_FIN_MES: bool(user_input.get(CONF_COMPARAR_FIN_MES)),
                        CONF_SEGUNDA_OPINION: bool(user_input.get(CONF_SEGUNDA_OPINION)),
                        CONF_COMPARADOR_DESTINO: user_input.get(CONF_COMPARADOR_DESTINO) or None,
                        CONF_COMPARADOR_ENVIO: user_input.get(CONF_COMPARADOR_ENVIO, "siempre"),
                        CONF_COMPARADOR_UMBRAL: float(user_input.get(CONF_COMPARADOR_UMBRAL) or 0),
                        CONF_COMPARADOR_FORMATO: user_input.get(CONF_COMPARADOR_FORMATO, "completo"),
                    }
                )
                return self._guardar()
            errores = errores_en_secciones(errores, {SECCION_ENVIO: _CAMPOS_ENVIO})

        # Tras un error manda lo tecleado, también lo que se haya vaciado.
        actual = self._datos if user_input is None else user_input
        envio = vol.Schema(
            {
                vol.Optional(
                    CONF_COMPARADOR_DESTINO,
                    description={"suggested_value": actual.get(CONF_COMPARADOR_DESTINO)},
                ): EntitySelector(EntitySelectorConfig(domain="notify")),
                vol.Optional(
                    CONF_COMPARADOR_ENVIO, default=actual.get(CONF_COMPARADOR_ENVIO, "siempre")
                ): _select(ENVIOS_COMPARADOR, CONF_COMPARADOR_ENVIO),
                vol.Optional(
                    CONF_COMPARADOR_UMBRAL, default=float(actual.get(CONF_COMPARADOR_UMBRAL) or 0)
                ): _RANGOS[CONF_COMPARADOR_UMBRAL],
                vol.Optional(
                    CONF_COMPARADOR_FORMATO, default=actual.get(CONF_COMPARADOR_FORMATO, "completo")
                ): _select(FORMATOS_COMPARADOR, CONF_COMPARADOR_FORMATO),
            }
        )
        esquema = vol.Schema(
            {
                vol.Optional(
                    CONF_CODIGO_POSTAL, description={"suggested_value": actual.get(CONF_CODIGO_POSTAL)}
                ): str,
                vol.Optional(CONF_SEGUNDA_OPINION, default=bool(actual.get(CONF_SEGUNDA_OPINION))): bool,
                vol.Optional(CONF_COMPARAR_MENSUAL, default=bool(actual.get(CONF_COMPARAR_MENSUAL))): bool,
                vol.Optional(CONF_COMPARAR_FIN_MES, default=bool(actual.get(CONF_COMPARAR_FIN_MES))): bool,
                vol.Required(SECCION_ENVIO): section(envio, {"collapsed": False}),
            }
        )
        return self.async_show_form(step_id="comparativa", data_schema=esquema, errors=errores)

    async def async_step_facturas(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Bloque «Facturas guardadas y en curso»."""
        self._cargar()
        errores: dict[str, str] = {}
        if user_input is not None:
            errores = errores_de_rango(user_input, _RANGOS)
        if user_input is not None and not errores:
            conservar = int(user_input.get(CONF_CONSERVAR) or MIN_CONSERVAR)
            if self._facturacion() is None and conservar < (self._datos.get(CONF_CONSERVAR) or MIN_CONSERVAR):
                # Sin cargar no se sabe qué facturas se borrarían: no se baja a ciegas.
                return self.async_abort(reason="no_cargada")
            if user_input is not self._por_confirmar and self._recorte(user_input):
                self._por_confirmar = user_input
                return await self.async_step_recorte_facturas()
            # Solo se guardan si se han cambiado alguna vez (sin la clave rige el valor de serie).
            if conservar != MIN_CONSERVAR or CONF_CONSERVAR in self._datos:
                self._datos[CONF_CONSERVAR] = conservar
            en_curso = user_input.get(
                CONF_FACTURA_EN_CURSO, self._datos.get(CONF_FACTURA_EN_CURSO, DEFAULT_EN_CURSO)
            )
            if en_curso != DEFAULT_EN_CURSO or CONF_FACTURA_EN_CURSO in self._datos:
                self._datos[CONF_FACTURA_EN_CURSO] = en_curso
            return self._guardar()

        actual = {**self._datos, **(user_input or {})}
        campos: dict[Any, Any] = {
            vol.Optional(CONF_CONSERVAR, default=int(actual.get(CONF_CONSERVAR) or MIN_CONSERVAR)): _RANGOS[
                CONF_CONSERVAR
            ]
        }
        if self._datos.get(CONF_TIPO_FUENTE) != FUENTE_NINGUNA:
            # Qué enseñar mientras la fuente no ha publicado las últimas horas (Datadis tarda días).
            campos[
                vol.Optional(
                    CONF_FACTURA_EN_CURSO, default=actual.get(CONF_FACTURA_EN_CURSO, DEFAULT_EN_CURSO)
                )
            ] = _select(list(MODOS_EN_CURSO), CONF_FACTURA_EN_CURSO)
        return self.async_show_form(step_id="facturas", data_schema=vol.Schema(campos), errors=errores)

    def _recorte(self, user_input: dict[str, Any]) -> list[dict[str, Any]]:
        """Las facturas guardadas que se borrarían con el nuevo «Meses de facturas que se conservan»."""
        facturacion = self._facturacion()
        if facturacion is None:
            return []
        return facturacion.recorte(int(user_input.get(CONF_CONSERVAR) or MIN_CONSERVAR))

    async def async_step_recorte_facturas(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Conservar menos borra las más antiguas: se dice cuáles y se confirma antes de guardar."""
        if user_input is not None:
            return await self.async_step_facturas(self._por_confirmar)
        sobran = self._recorte(self._por_confirmar)
        return self.async_show_form(
            step_id="recorte_facturas",
            data_schema=vol.Schema({}),
            description_placeholders={
                "n": str(len(sobran)),
                "desde": _dma(date.fromisoformat(sobran[0]["inicio"])),
                "hasta": _dma(date.fromisoformat(sobran[-1]["fin"])),
            },
        )

    # --- factura real (conciliación) -------------------------------------------------

    def _facturacion(self) -> Any:
        """Coordinador de facturación del suministro (None si la integración no está cargada)."""
        if not self._reconfigurando:
            return None
        datos = getattr(self._get_entry(), "runtime_data", None)
        return getattr(datos, "suministros", {}).get(self._reconfigure_subentry_id)

    def _inicio_periodo_actual(self) -> str | None:
        """La fecha que de verdad rige: el inicio del periodo en curso (avanza con cada cierre o
        factura), no la que se tecleó en el alta."""
        facturacion = self._facturacion()
        if facturacion is not None and facturacion.inicio_periodo is not None:
            return facturacion.inicio_periodo.isoformat()
        return self._datos.get(CONF_FIN_ULTIMA_FACTURA)

    def _validar_fin_ultima_factura(self, fin: str | None) -> str | None:
        """No puede ser futura ni anterior al fin de una factura real ya introducida (esa manda)."""
        if not fin:
            return None
        if date.fromisoformat(fin) > dt_util.now(REFERENCE_TZ).date():
            return "fin_factura_futura"
        facturacion = self._facturacion()
        conciliada = facturacion.ultima_conciliada() if facturacion is not None else None
        if conciliada is not None and date.fromisoformat(fin) < date.fromisoformat(conciliada["fin"]):
            return "antes_de_factura_real"
        return None

    async def async_step_factura_real(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Subir el PDF de la factura (opcional) para rellenar el formulario."""
        if self._facturacion() is None:
            return self.async_abort(reason="no_cargada")
        errores: dict[str, str] = {}
        self._leida = None
        if user_input is not None:
            archivo = user_input.get("pdf")
            if not archivo:
                return await self.async_step_factura_datos()
            try:
                leidas = await self.hass.async_add_executor_job(_leer_subida, self.hass, archivo)
            except ValueError:
                errores["pdf"] = "pdf_no_subido"
            else:
                if leidas.zip:
                    leidas.apartar_no_validas(dt_util.now(REFERENCE_TZ).date())
                    if not leidas.buenas:
                        errores["pdf"] = "csv_sin_facturas" if leidas.csv else "zip_sin_facturas"
                    else:
                        self._lote = leidas
                        return await self.async_step_factura_lote()
                elif leidas.buenas:
                    self._leida = leidas.buenas[0][1]
                    return await self.async_step_factura_datos()
                else:
                    errores["pdf"] = leidas.malas[0][1]
        esquema = vol.Schema(
            {
                vol.Optional("pdf"): FileSelector(
                    FileSelectorConfig(accept=".pdf,.zip,.csv,application/pdf,application/zip,text/csv")
                )
            }
        )
        return self.async_show_form(step_id="factura_real", data_schema=esquema, errors=errores)

    async def async_step_factura_datos(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Datos de la factura real; si vienen del PDF, el usuario solo tiene que revisarlos."""
        facturacion = self._facturacion()
        if facturacion is None:
            return self.async_abort(reason="no_cargada")
        errores: dict[str, str] = {}
        if user_input is not None:
            errores = {
                campo: "obligatorio"
                for campo in ("kwh_p1", "kwh_p2", "kwh_p3", "total")
                if user_input.get(campo) is None
            }
            errores.update(errores_de_rango(user_input, _RANGOS_FACTURA_REAL))
            if not errores:
                errores = await self._conciliar_del_formulario(facturacion, user_input)
            if not errores:
                return await self.async_step_factura_hecha()

        sugerido = self._sugerencia_factura(facturacion)
        actual = {**sugerido, **(user_input or {})}

        def _campo(clave: str, obligatorio: bool = True) -> vol.Marker:
            tipo = vol.Required if obligatorio else vol.Optional
            return tipo(clave, description={"suggested_value": actual.get(clave)})

        esquema = vol.Schema(
            {
                _campo("inicio"): DateSelector(),
                _campo("fin"): DateSelector(),
                _campo("emision", False): DateSelector(),
                # Opcionales en el esquema: como obligatorios y sin valor, el frontend los rellena con
                # un 0 que parece un dato. Que estén rellenos se comprueba arriba.
                _campo("kwh_p1", False): _KWH_FACTURA,
                _campo("kwh_p2", False): _KWH_FACTURA,
                _campo("kwh_p3", False): _KWH_FACTURA,
                _campo("total", False): _RANGOS_FACTURA_REAL["total"],
                _campo("kwh_bonificados", False): _KWH_FACTURA,
            }
        )
        return self.async_show_form(step_id="factura_datos", data_schema=esquema, errors=errores)

    async def _conciliar_del_formulario(self, facturacion: Any, datos: dict[str, Any]) -> dict[str, str]:
        """Concilia lo tecleado; devuelve los errores por campo (vacío si ha entrado)."""
        inicio = date.fromisoformat(datos["inicio"])
        fin = date.fromisoformat(datos["fin"])
        emision = datos.get("emision")
        bonificados = datos.get("kwh_bonificados")
        kwh = {p: int(datos[f"kwh_{p.lower()}"]) for p in ("P1", "P2", "P3")}
        total = Decimal(str(datos["total"])).quantize(Decimal("0.01"))
        bonificados = int(bonificados) if bonificados is not None else None
        if errores := errores_factura(kwh, total, bonificados):
            return errores
        try:
            self._hecha_guardada = await facturacion.async_conciliar(
                inicio=inicio,
                fin=fin,
                emision=date.fromisoformat(emision) if emision else None,
                kwh=kwh,
                total=total,
                bonificados=bonificados,
            )
        except FacturaFutura:
            return {"fin": "factura_futura"}
        except ValueError:
            return {"base": "periodo_no_valido"}
        self._hecha = (inicio, fin)
        return {}

    async def async_step_factura_hecha(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Factura introducida: añadir otra sin salir, o terminar."""
        inicio, fin = self._hecha
        return self.async_show_menu(
            step_id="factura_hecha",
            menu_options=["factura_real", "terminar"],
            description_placeholders={
                "inicio": _dma(inicio),
                "fin": _dma(fin),
                "aviso": "" if self._hecha_guardada else self._aviso_no_caben(1),
            },
        )

    async def async_step_terminar(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        inicio, fin = self._hecha
        return self.async_abort(
            reason="factura_conciliada",
            description_placeholders={"inicio": inicio.isoformat(), "fin": fin.isoformat()},
        )

    def _aviso_no_caben(self, n: int) -> str:
        facturacion = self._facturacion()
        if not n or facturacion is None:
            return ""
        return "\n\n⚠️ " + aviso_no_caben(n, facturacion.conservar, idioma(self.hass.config.language))

    async def async_step_factura_lote(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Varias facturas de un ZIP: se revisa la lista y se introducen todas de una vez."""
        facturacion = self._facturacion()
        if facturacion is None:
            return self.async_abort(reason="no_cargada")
        lote = self._lote
        buenas = sorted(lote.buenas, key=lambda x: x[1].inicio)
        if user_input is not None:
            hechas = 0
            fallidas: list[str] = []
            for nombre, f in buenas:
                try:
                    await facturacion.async_conciliar(
                        inicio=f.inicio,
                        fin=f.fin,
                        emision=f.emision,
                        kwh=dict(f.kwh),
                        total=f.total,
                        bonificados=f.bonificados,
                        comprobar=False,
                    )
                except ValueError:
                    _LOGGER.warning("Factura %s del ZIP no válida (%s – %s)", nombre, f.inicio, f.fin)
                    fallidas.append(nombre)
                else:
                    hechas += 1
            if hechas:
                # Una sola consulta a la CNMC (la de la última factura, la que sale en el sensor)
                # en lugar de una por factura del ZIP.
                facturacion.programar_comprobacion()
            return self.async_abort(
                reason="lote_conciliado",
                description_placeholders={
                    "n": str(hechas),
                    "fallidas": f" ✗ {', '.join(fallidas)}" if fallidas else "",
                },
            )
        lineas = [f"- {_dma(f.inicio)} – {_dma(f.fin)}: **{_euros_texto(f.total)}**" for _, f in buenas]
        lengua = idioma(self.hass.config.language)
        motivos = MOTIVOS_ZIP[lengua]
        malas = [f"- {nombre}: {motivos.get(motivo, motivo)}" for nombre, motivo in lote.malas]
        return self.async_show_form(
            step_id="factura_lote",
            data_schema=vol.Schema({}),
            description_placeholders={
                "n": str(len(buenas)),
                "lista": "\n".join(lineas),
                "descartadas": (("\n\n" + QUEDAN_FUERA[lengua] + "\n" + "\n".join(malas)) if malas else "")
                + self._aviso_no_caben(facturacion.no_caben([(f.inicio, f.fin) for _, f in buenas])),
            },
        )

    def _sugerencia_factura(self, facturacion: Any) -> dict[str, Any]:
        if self._leida is not None:
            return campos_factura(self._leida)
        pendiente = facturacion.periodo_pendiente()
        if pendiente is None:
            return {}
        inicio, fin = pendiente
        dias = int(self._get_reconfigure_subentry().data.get(CONF_DIAS_EMISION, DEFAULT_DIAS_EMISION))
        return {
            "inicio": inicio.isoformat(),
            "fin": fin.isoformat(),
            "emision": (fin + timedelta(days=dias)).isoformat(),
        }

    # --- validación -----------------------------------------------------------------

    def _validar_fuente(self, tipo: str, fuente: str | None) -> str | None:
        excluir = self._reconfigure_subentry_id if self._reconfigurando else None
        return validar_fuente(self.hass, self._get_entry(), tipo, fuente, excluir)


# Límites de lo subido (para no leer un ZIP enorme o malicioso). Una factura de la COR pesa ~1 MiB;
# 12 PDF son un año entero. Dentro del ZIP se cuentan los bytes descomprimidos de verdad, no los
# que declara el propio ZIP, así que lo leído nunca pasa de 12 × 4 MiB.
MAX_FACTURAS_ZIP = 12
MAX_BYTES_PDF = 4 * 1024 * 1024
MAX_BYTES_ZIP = 50 * 1024 * 1024
# Directorio central de un ZIP: un mínimo de 46 bytes por entrada, así que caben ~5.000. Con 12 PDF y
# sus carpetas sobra; se mira antes de abrirlo porque zipfile crea un objeto por entrada al abrirlo.
MAX_BYTES_DIRECTORIO_ZIP = 256 * 1024
MAX_SOBRAN_NOMBRADOS = 20  # de los PDF que sobran, cuántos se nombran en el formulario
MOTIVOS_ZIP = {
    "es": {
        "pdf_no_reconocido": "no se reconoce (solo facturas de la Comercializadora Regulada, Gas & Power)",
        "es_abono": "es un abono (importe negativo)",
        "demasiado_grande": "demasiado grande",
        "sobran": f"hay más de {MAX_FACTURAS_ZIP} PDF en el ZIP",
        "no_legible": "no se puede descomprimir (¿con contraseña o dañado?)",
        "factura_futura": "acaba después de hoy (revisa las fechas de la factura)",
        "periodo_no_valido": "el periodo no tiene entre 1 y 62 días",
        "datos_no_validos": "importe a cero o más kWh bonificados que consumidos",
        "pdf_no_subido": "no se ha podido leer el archivo subido (vuelve a subirlo)",
        "csv_no_reconocido": "no es un CSV exportado por la integración",
        "csv_filas": "hay filas que no se entienden (revisa fechas y números)",
        "no_son_reales": "estimadas o calculadas: no se importan, la integración las vuelve a calcular",
    },
    "en": {
        "pdf_no_reconocido": "not recognised (only bills from Comercializadora Regulada, Gas & Power)",
        "es_abono": "it is a credit note (negative amount)",
        "demasiado_grande": "too large",
        "sobran": f"more than {MAX_FACTURAS_ZIP} PDFs in the ZIP",
        "no_legible": "cannot be extracted (password-protected or damaged?)",
        "factura_futura": "ends after today (check the bill dates)",
        "periodo_no_valido": "the period is not between 1 and 62 days",
        "datos_no_validos": "zero amount, or more discounted kWh than consumed",
        "pdf_no_subido": "the uploaded file could not be read (upload it again)",
        "csv_no_reconocido": "not a CSV exported by the integration",
        "csv_filas": "some rows cannot be read (check dates and numbers)",
        "no_son_reales": "estimated or calculated: not imported, the integration works them out again",
    },
    "ca": {
        "pdf_no_reconocido": "no es reconeix (només factures de la Comercializadora Regulada, Gas & Power)",
        "es_abono": "és un abonament (import negatiu)",
        "demasiado_grande": "massa gran",
        "sobran": f"hi ha més de {MAX_FACTURAS_ZIP} PDF al ZIP",
        "no_legible": "no es pot descomprimir (té contrasenya o està malmès?)",
        "factura_futura": "acaba després d'avui (revisa les dates de la factura)",
        "periodo_no_valido": "el període no té entre 1 i 62 dies",
        "datos_no_validos": "import a zero o més kWh bonificats que consumits",
        "pdf_no_subido": "no s'ha pogut llegir el fitxer pujat (torna'l a pujar)",
        "csv_no_reconocido": "no és un CSV exportat per la integració",
        "csv_filas": "hi ha files que no s'entenen (revisa dates i números)",
        "no_son_reales": "estimades o calculades: no s'importen, la integració les torna a calcular",
    },
    "gl": {
        "pdf_no_reconocido": "non se recoñece (só facturas da Comercializadora Regulada, Gas & Power)",
        "es_abono": "é un abono (importe negativo)",
        "demasiado_grande": "demasiado grande",
        "sobran": f"hai máis de {MAX_FACTURAS_ZIP} PDF no ZIP",
        "no_legible": "non se pode descomprimir (ten contrasinal ou está danado?)",
        "factura_futura": "remata despois de hoxe (revisa as datas da factura)",
        "periodo_no_valido": "o período non ten entre 1 e 62 días",
        "datos_no_validos": "importe a cero ou máis kWh bonificados que consumidos",
        "pdf_no_subido": "non se puido ler o ficheiro subido (vólveo subir)",
        "csv_no_reconocido": "non é un CSV exportado pola integración",
        "csv_filas": "hai filas que non se entenden (revisa datas e números)",
        "no_son_reales": "estimadas ou calculadas: non se importan, a integración vólveas calcular",
    },
    "eu": {
        "pdf_no_reconocido": "ez da ezagutzen (Comercializadora Regulada, Gas & Power-en fakturak soilik)",
        "es_abono": "abonu bat da (zenbateko negatiboa)",
        "demasiado_grande": "handiegia",
        "sobran": f"{MAX_FACTURAS_ZIP} PDF baino gehiago daude ZIPean",
        "no_legible": "ezin da deskonprimitu (pasahitza du edo hondatuta dago?)",
        "factura_futura": "gaur baino geroago amaitzen da (berrikusi fakturaren datak)",
        "periodo_no_valido": "aldiak ez ditu 1 eta 62 egun artean",
        "datos_no_validos": "zenbatekoa zero da, edo kWh hobaridunak kontsumitutakoak baino gehiago dira",
        "pdf_no_subido": "ezin izan da igotako fitxategia irakurri (igo ezazu berriro)",
        "csv_no_reconocido": "ez da integrazioak esportatutako CSV bat",
        "csv_filas": "ulertzen ez diren errenkadak daude (berrikusi datak eta zenbakiak)",
        "no_son_reales": "zenbatetsiak edo kalkulatuak: ez dira inportatzen, integrazioak berriz egiten ditu",
    },
}
# Encabezado de las facturas del ZIP que no entran (formulario del lote).
QUEDAN_FUERA = {
    "es": "Se quedan fuera:",
    "en": "Left out:",
    "ca": "Es queden fora:",
    "gl": "Quedan fóra:",
    "eu": "Kanpoan geratzen dira:",
}
# Facturas más antiguas que las que se conservan: entrarían y se borrarían, así que se avisa antes.
NO_CABEN = {
    "es": (
        "1 factura no se guardará: es más antigua que las {maximo} que se conservan. Para guardarla, sube "
        "antes «Meses de facturas que se conservan» en las opciones del suministro.",
        "{n} facturas no se guardarán: son más antiguas que las {maximo} que se conservan. Para "
        "guardarlas, sube antes «Meses de facturas que se conservan» en las opciones del suministro.",
    ),
    "en": (
        "1 bill will not be kept: it is older than the {maximo} that are kept. To keep it, first raise "
        "“Months of bills to keep” in the supply options.",
        "{n} bills will not be kept: they are older than the {maximo} that are kept. To keep them, first "
        "raise “Months of bills to keep” in the supply options.",
    ),
    "ca": (
        "1 factura no es desarà: és més antiga que les {maximo} que es conserven. Per desar-la, apuja "
        "abans «Mesos de factures que es conserven» a les opcions del subministrament.",
        "{n} factures no es desaran: són més antigues que les {maximo} que es conserven. Per desar-les, "
        "apuja abans «Mesos de factures que es conserven» a les opcions del subministrament.",
    ),
    "gl": (
        "1 factura non se gardará: é máis antiga ca as {maximo} que se conservan. Para gardala, sobe antes "
        "«Meses de facturas que se conservan» nas opcións da subministración.",
        "{n} facturas non se gardarán: son máis antigas ca as {maximo} que se conservan. Para gardalas, "
        "sobe antes «Meses de facturas que se conservan» nas opcións da subministración.",
    ),
    "eu": (
        "Faktura 1 ez da gordeko: gordetzen diren {maximo} fakturak baino zaharragoa da. Gordetzeko, igo "
        "lehenik «Gordetzen diren faktura-hilabeteak» hornidura-puntuaren aukeretan.",
        "{n} faktura ez dira gordeko: gordetzen diren {maximo} fakturak baino zaharragoak dira. "
        "Gordetzeko, igo lehenik «Gordetzen diren faktura-hilabeteak» hornidura-puntuaren aukeretan.",
    ),
}


def aviso_no_caben(n: int, maximo: int, lengua: str) -> str:
    una, varias = NO_CABEN[lengua]
    return (una if n == 1 else varias).format(n=n, maximo=maximo)


@dataclass
class Subida:
    """Facturas leídas de lo subido: un PDF, un ZIP con varios o un CSV exportado (con varias)."""

    zip: bool  # varias facturas a la vez (ZIP o CSV): se revisan en lista
    buenas: list[tuple[str, DatosFactura]] = field(default_factory=list)
    malas: list[tuple[str, str]] = field(default_factory=list)  # (archivo, motivo)
    csv: bool = False

    def apartar_no_validas(self, hoy: date) -> None:
        """Aparta, con su motivo, las que el motor rechazaría al introducirlas (antes se
        descartaban en silencio después de pulsar Enviar)."""
        for nombre, f in list(self.buenas):
            if f.fin > hoy:
                motivo = "factura_futura"
            elif f.fin <= f.inicio or (f.fin - f.inicio).days > 62:
                motivo = "periodo_no_valido"
            elif errores_factura(f.kwh, f.total, f.bonificados):
                motivo = "datos_no_validos"
            else:
                continue
            self.buenas.remove((nombre, f))
            self.malas.append((nombre, motivo))

    def leer_csv(self, nombre: str, contenido: bytes) -> None:
        """Las facturas reales de un CSV exportado (cada una con su línea del fichero)."""
        self.csv = True
        try:
            buenas, malas, no_reales = leer_csv(contenido)
        except CsvNoReconocido as exc:
            _LOGGER.info("CSV de facturas no reconocido (%s): %s", nombre, exc)
            self.malas.append((nombre, "csv_no_reconocido"))
            return
        self.buenas += [(f"{nombre} · {n}", f) for n, f in buenas]
        if malas:
            self.malas.append(
                (f"{nombre} · {', '.join(map(str, malas[:MAX_SOBRAN_NOMBRADOS]))}", "csv_filas")
            )
        if no_reales:
            self.malas.append((f"{nombre} ({no_reales})", "no_son_reales"))

    def leer(self, nombre: str, contenido: bytes) -> None:
        try:
            factura = leer_factura(contenido)
        except FacturaNoReconocida as exc:
            _LOGGER.info("PDF de factura no reconocido (%s): %s", nombre, exc)
            self.malas.append((nombre, "pdf_no_reconocido"))
            return
        if factura.total < 0:
            self.malas.append((nombre, "es_abono"))
        else:
            self.buenas.append((nombre, factura))


def campos_factura(f: DatosFactura) -> dict[str, Any]:
    """Una factura leída con los campos del formulario `factura_datos` (y del servicio
    `conciliar_factura`)."""
    return {
        "inicio": f.inicio.isoformat(),
        "fin": f.fin.isoformat(),
        "emision": f.emision.isoformat() if f.emision else None,
        **{f"kwh_{p.lower()}": v for p, v in f.kwh.items()},
        "total": float(f.total),
        "kwh_bonificados": f.bonificados,
    }


def _leer_subida(hass: Any, archivo: str) -> Subida:
    """Lee el PDF (o el ZIP de PDF, o el CSV exportado) subido con el selector de archivos, en el ejecutor."""
    from homeassistant.components.file_upload import process_uploaded_file

    with process_uploaded_file(hass, archivo) as ruta:
        nombre = Path(ruta).name
        with Path(ruta).open("rb") as f:
            es_zip = f.read(2) == b"PK"
            es_csv = not es_zip and nombre.lower().endswith(".csv")
            maximo = MAX_BYTES_ZIP if es_zip else MAX_BYTES_CSV if es_csv else MAX_BYTES_PDF
            if os.fstat(f.fileno()).st_size > maximo:
                return Subida(zip=False, malas=[(nombre, "demasiado_grande")])
            f.seek(0)
            contenido = f.read()
    if es_csv:
        subida = Subida(zip=True)
        subida.leer_csv(nombre, contenido)
        return subida
    if not es_zip:
        subida = Subida(zip=False)
        subida.leer(nombre, contenido)
        return subida
    subida = Subida(zip=True)
    if _directorio_zip_excesivo(contenido):
        subida.zip = False  # se rechaza entero, igual que un archivo demasiado grande
        subida.malas.append((nombre, "demasiado_grande"))
        return subida
    try:
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            pdfs = [
                i
                for i in z.infolist()
                if not i.is_dir()
                and i.filename.lower().endswith(".pdf")
                and not Path(i.filename).name.startswith(".")
                and "__MACOSX" not in i.filename
            ]
            for n, info in enumerate(pdfs):
                nombre = Path(info.filename).name
                if n >= MAX_FACTURAS_ZIP + MAX_SOBRAN_NOMBRADOS:
                    subida.malas.append((f"… {len(pdfs) - n}", "sobran"))
                    break
                if n >= MAX_FACTURAS_ZIP:
                    subida.malas.append((nombre, "sobran"))
                elif info.file_size > MAX_BYTES_PDF:
                    subida.malas.append((nombre, "demasiado_grande"))
                else:
                    try:
                        datos = _leer_miembro(z, info)
                    except (
                        zipfile.BadZipFile,
                        RuntimeError,
                        NotImplementedError,
                        zlib.error,
                        EOFError,
                        OSError,
                    ):
                        # Con contraseña, dañado (CRC) o con una compresión que zipfile no conoce.
                        subida.malas.append((nombre, "no_legible"))
                        continue
                    if datos is None:
                        subida.malas.append((nombre, "demasiado_grande"))
                    else:
                        subida.leer(nombre, datos)
    except zipfile.BadZipFile as exc:
        raise ValueError("ZIP no válido") from exc
    return subida


def _directorio_zip_excesivo(contenido: bytes) -> bool:
    """¿El directorio central del ZIP pasa del tope? Se lee del registro final, sin abrir el ZIP.

    Se mira su tamaño y no el número de entradas que declara: zipfile lee todo el directorio aunque
    el contador mienta. Si no se encuentra el registro, decide zipfile (ZIP no válido).
    """
    fin = contenido.rfind(b"PK\x05\x06", max(0, len(contenido) - 66 * 1024))
    if fin < 0 or fin + 22 > len(contenido):
        return False
    tamano = int.from_bytes(contenido[fin + 12 : fin + 16], "little")
    return tamano > MAX_BYTES_DIRECTORIO_ZIP


def _leer_miembro(z: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes | None:
    """Descomprime un PDF del ZIP por bloques; None si pasa de MAX_BYTES_PDF (diga lo que diga el ZIP)."""
    with z.open(info) as f:
        datos = f.read(MAX_BYTES_PDF + 1)
    return None if len(datos) > MAX_BYTES_PDF else datos


def _dma(d: date) -> str:
    return f"{d:%d/%m/%Y}"


def _euros_texto(x: Decimal) -> str:
    return f"{x:.2f} €".replace(".", ",")
