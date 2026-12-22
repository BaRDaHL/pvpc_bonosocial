"""The PVPC Next integration to collect Spain official electric prices."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_TOKEN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from ..const import (
    ATTR_BETTER_PRICE_TARGET,
    ATTR_PRICE_MODE,
    ATTR_TARIFF,
    CONF_BONO,
    DEFAULT_BETTER_PRICE_TARGET,
    DEFAULT_PRICE_MODE,
    DOMAIN,
    SUBENTRY_SUMINISTRO,
    normalize_better_price_target,
    normalize_price_mode,
)
from ..engine import Tarifas
from ..helpers import ZONA_CANARIAS, config_entrada, potencia_contratada
from ..idiomas import fecha, idioma, numero
from .aiopvpc import DEFAULT_POWER_KW, BadApiTokenAuthError, EsiosApiData, PVPCData
from .aiopvpc.const import (
    KEY_PVPC,
    PRICE_PRECISION,
    REFERENCE_TZ,
    SENSOR_KEY_TO_DATAID,
    TARIFFS,
    UTC_TZ,
    normalize_tariff,
)
from .aiopvpc.pvpc_tariff import _price_period_key
from .historico import HistoricoPrecios
from .periodos import discrepancias, horas_sin_casar

_LOGGER = logging.getLogger(__name__)

PVPCConfigEntry = ConfigEntry["ElecPricesDataUpdateCoordinator"]

INTERVALO_HISTORICO = timedelta(minutes=30)
INTERVALO_PRECIOS = timedelta(minutes=30)
# Sin precios frescos de ESIOS (arranque con ESIOS caído): se reintenta antes que cada 30 min,
# pero sin el ritmo del reintento de HA (segundos), que con Incapsula alarga el bloqueo.
REINTENTO_SIN_PRECIOS = timedelta(minutes=5)
ISSUE_PERIODOS = "periodos_discrepantes"
ISSUE_PEAJES = "tabla_peajes_desfasada"
ISSUE_TARIFAS = "tarifas_por_revisar"
DIAS_AVISO_PEAJES = 7  # días publicados más recientes en los que se mira si la tabla casa
MAX_HORAS_EN_AVISO = 6
# Descuento de la tabla de tarifas que se aplica a cada tipo de bono: solo interesa a quien lo tiene.
DESCUENTO_DE_BONO = {
    "vulnerable": "descuento_bono_vulnerable",
    "severo": "descuento_bono_severo",
    "severo_exclusion": "descuento_bono_severo",
}
# Lo que se añade en el aviso al nombre de un descuento provisional.
DESCUENTO_PROVISIONAL = {
    "es": "{nombre}: se aplica un {valor} % provisional",
    "en": "{nombre}: a provisional {valor}% is applied",
    "ca": "{nombre}: s'aplica un {valor} % provisional",
    "gl": "{nombre}: aplícase un {valor} % provisional",
    "eu": "{nombre}: behin-behineko % {valor} aplikatzen da",
}
# Nombre de cada concepto de la tabla de tarifas (engine/tarifas.json) en el aviso de valores por
# revisar, en el idioma de HA. Un concepto que no esté aquí sale con su clave.
NOMBRES_CONCEPTO = {
    "es": {
        "peaje_potencia_p1": "peajes y cargos de potencia P1",
        "peaje_potencia_p2": "peajes y cargos de potencia P2",
        "peaje_energia_p1": "peajes y cargos de energía P1",
        "peaje_energia_p2": "peajes y cargos de energía P2",
        "peaje_energia_p3": "peajes y cargos de energía P3",
        "margen_comercializacion": "margen de comercialización",
        "financiacion_bono_social": "financiación del bono social",
        "alquiler_contador": "alquiler del contador",
        "descuento_bono_vulnerable": "descuento del bono social (vulnerable)",
        "descuento_bono_severo": "descuento del bono social (vulnerable severo)",
        "iee_tipo": "impuesto eléctrico (tipo)",
        "iee_minimo": "impuesto eléctrico (mínimo)",
        "iva": "IVA",
    },
    "en": {
        "peaje_potencia_p1": "power access tolls and charges P1",
        "peaje_potencia_p2": "power access tolls and charges P2",
        "peaje_energia_p1": "energy access tolls and charges P1",
        "peaje_energia_p2": "energy access tolls and charges P2",
        "peaje_energia_p3": "energy access tolls and charges P3",
        "margen_comercializacion": "retail margin",
        "financiacion_bono_social": "social bonus financing",
        "alquiler_contador": "meter rental",
        "descuento_bono_vulnerable": "social bonus discount (vulnerable)",
        "descuento_bono_severo": "social bonus discount (severely vulnerable)",
        "iee_tipo": "electricity tax (rate)",
        "iee_minimo": "electricity tax (minimum)",
        "iva": "VAT",
    },
    "ca": {
        "peaje_potencia_p1": "peatges i càrrecs de potència P1",
        "peaje_potencia_p2": "peatges i càrrecs de potència P2",
        "peaje_energia_p1": "peatges i càrrecs d'energia P1",
        "peaje_energia_p2": "peatges i càrrecs d'energia P2",
        "peaje_energia_p3": "peatges i càrrecs d'energia P3",
        "margen_comercializacion": "marge de comercialització",
        "financiacion_bono_social": "finançament del bo social",
        "alquiler_contador": "lloguer del comptador",
        "descuento_bono_vulnerable": "descompte del bo social (vulnerable)",
        "descuento_bono_severo": "descompte del bo social (vulnerable sever)",
        "iee_tipo": "impost elèctric (tipus)",
        "iee_minimo": "impost elèctric (mínim)",
        "iva": "IVA",
    },
    "gl": {
        "peaje_potencia_p1": "peaxes e cargos de potencia P1",
        "peaje_potencia_p2": "peaxes e cargos de potencia P2",
        "peaje_energia_p1": "peaxes e cargos de enerxía P1",
        "peaje_energia_p2": "peaxes e cargos de enerxía P2",
        "peaje_energia_p3": "peaxes e cargos de enerxía P3",
        "margen_comercializacion": "marxe de comercialización",
        "financiacion_bono_social": "financiamento do bono social",
        "alquiler_contador": "aluguer do contador",
        "descuento_bono_vulnerable": "desconto do bono social (vulnerable)",
        "descuento_bono_severo": "desconto do bono social (vulnerable severo)",
        "iee_tipo": "imposto eléctrico (tipo)",
        "iee_minimo": "imposto eléctrico (mínimo)",
        "iva": "IVE",
    },
    "eu": {
        "peaje_potencia_p1": "potentziaren bidesariak eta kargak P1",
        "peaje_potencia_p2": "potentziaren bidesariak eta kargak P2",
        "peaje_energia_p1": "energiaren bidesariak eta kargak P1",
        "peaje_energia_p2": "energiaren bidesariak eta kargak P2",
        "peaje_energia_p3": "energiaren bidesariak eta kargak P3",
        "margen_comercializacion": "merkaturatze-marjina",
        "financiacion_bono_social": "gizarte-bonuaren finantzaketa",
        "alquiler_contador": "kontagailuaren alokairua",
        "descuento_bono_vulnerable": "gizarte-bonuaren deskontua (kaltebera)",
        "descuento_bono_severo": "gizarte-bonuaren deskontua (kaltebera larria)",
        "iee_tipo": "elektrizitatearen gaineko zerga (tasa)",
        "iee_minimo": "elektrizitatearen gaineko zerga (gutxienekoa)",
        "iva": "BEZ",
    },
}


def zona_de_tarifa(tariff: str) -> str:
    """Zona del archivo 70: PCB (Península, Baleares, Canarias) o CYM (Ceuta y Melilla)."""
    return "PCB" if normalize_tariff(tariff) == TARIFFS[0] else "CYM"


def _en_hora_de_precios(publicado: Callable[[datetime], str | None]) -> Callable[[datetime], str | None]:
    """El periodo publicado a la hora «h» local: en Canarias, la hora «h» del archivo 70 es la
    canaria y el histórico la guarda con la de Madrid (como `helpers.ahora_precios`)."""

    def periodo(local: datetime) -> str | None:
        if getattr(local.tzinfo, "key", None) == ZONA_CANARIAS:
            local = local.replace(tzinfo=REFERENCE_TZ, fold=local.fold)
        return publicado(local)

    return periodo


class ElecPricesDataUpdateCoordinator(  # pylint: disable=too-few-public-methods
    DataUpdateCoordinator[EsiosApiData]
):
    """Class to manage fetching Electricity prices data from API."""

    config_entry: PVPCConfigEntry
    historico: HistoricoPrecios | None = None
    suministros: dict = {}  # noqa: RUF012 (se reasigna por instancia al arrancar)
    datadis: dict = {}  # noqa: RUF012 (se reasigna por instancia al arrancar)
    comparadores: dict = {}  # noqa: RUF012 (se reasigna por instancia al arrancar)

    def __init__(
        self,
        hass: HomeAssistant,
        entry: PVPCConfigEntry,
        sensor_keys: set[str],
        use_private_api: bool,
    ) -> None:
        """Initialize."""
        config = config_entrada(entry)

        # Potencia del primer suministro (o de la entrada, si viene de antes de la v1.2.2); sin
        # ninguna, la API usa la de PVPC Next pero «potencia disponible» no da valor.
        self.potencia_contratada = potencia_contratada(entry)
        power_p1, power_p3 = self.potencia_contratada or (DEFAULT_POWER_KW, DEFAULT_POWER_KW)
        better_price_target = normalize_better_price_target(
            config.get(ATTR_BETTER_PRICE_TARGET, DEFAULT_BETTER_PRICE_TARGET)
        )
        configured_price_mode = normalize_price_mode(config.get(ATTR_PRICE_MODE, DEFAULT_PRICE_MODE))
        effective_price_mode = (
            configured_price_mode if configured_price_mode != "indexed" or use_private_api else "pvpc"
        )
        api_token = config.get(CONF_API_TOKEN) if use_private_api else None
        self._price_mode = effective_price_mode
        if configured_price_mode == "indexed" and not use_private_api:
            _LOGGER.warning("Indexed mode requested but private API is disabled; falling back to PVPC mode")

        self.api = PVPCData(
            session=async_get_clientsession(hass),
            tariff=config[ATTR_TARIFF],
            local_timezone=dt_util.get_time_zone(hass.config.time_zone) or hass.config.time_zone,
            power=power_p1,
            power_valley=power_p3,
            api_token=api_token,
            sensor_keys=tuple(sensor_keys),
        )
        self._better_price_target = better_price_target
        # Los datos son la semilla del histórico (ESIOS no respondió al arrancar), no una descarga.
        self._semilla = False
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=INTERVALO_PRECIOS,
        )

    @property
    def entry_id(self) -> str:
        """Return entry ID."""
        return self.config_entry.entry_id

    @property
    def better_price_target(self) -> str:
        """Return canonical better-price target label."""
        return self._better_price_target

    @property
    def price_mode(self) -> str:
        """Return effective price mode."""
        return self._price_mode

    async def _async_update_data(self) -> EsiosApiData:
        """Update electricity prices from the ESIOS API."""
        now = dt_util.utcnow()
        # Con la semilla del histórico se descarga como en la primera carga: si se le pasara,
        # aiopvpc vería los precios de hoy y no los pediría nunca a ESIOS.
        actuales = None if self._semilla else self.data
        try:
            api_data = await self.api.async_update_all(actuales, now)
        except BadApiTokenAuthError as exc:
            self._reponer_semilla(now)
            raise ConfigEntryAuthFailed from exc
        except Exception:
            self._reponer_semilla(now)
            raise
        if not api_data or not api_data.sensors or not any(api_data.availability.values()):
            if self.data is None or self._semilla:
                self.update_interval = REINTENTO_SIN_PRECIOS
            self._reponer_semilla(now)
            raise UpdateFailed
        self._semilla = False
        self.update_interval = INTERVALO_PRECIOS
        self._log_api_fetch(api_data, now)
        return api_data

    @callback
    def async_al_empezar_hora(self, now: datetime) -> None:
        """Al empezar cada hora: un único cálculo y todas las entidades al día a la vez.

        Con un temporizador por entidad, las que no tenían el suyo (mínimo y máximo) se quedaban con
        los valores de ayer hasta el siguiente refresco, hasta 30 minutos después de medianoche.
        """
        if self.data is not None:
            for clave in list(self.data.sensors):
                self.api.process_state_and_attributes(self.data, clave, now)
        self.async_update_listeners()

    def _reponer_semilla(self, now: datetime) -> None:
        """Tras un reintento fallido con la semilla, vuelve a calcular su estado en el API.

        `async_update_all(None)` deja el estado y los atributos del API compartido vacíos (no
        había datos que procesar) y los sensores pasarían a «desconocido» en su siguiente
        escritura, aunque el coordinador siga teniendo la semilla.
        """
        if self._semilla and self.data is not None:
            self.api.process_state_and_attributes(self.data, KEY_PVPC, now)

    @property
    def sin_precios_frescos(self) -> bool:
        """ESIOS aún no ha respondido desde el arranque (precios de la semilla o ninguno)."""
        return self.data is None or self._semilla

    def sembrar_desde_historico(self) -> bool:
        """Si ESIOS no responde al arrancar, los precios de hoy (y mañana) salen del histórico.

        El histórico guarda el mismo archivo 70 público que descarga aiopvpc, así que la serie
        es la misma (€/kWh redondeados como en `extract_prices_from_esios_public`, con la hora
        «h» del archivo como hora local, también en Canarias). Solo sirve para el precio PVPC: el
        indexado y los de la API privada quedan no disponibles hasta que ESIOS responda. Devuelve
        False si el histórico no tiene la hora actual (no hay nada que enseñar).
        """
        if self.data is not None or self.historico is None:
            return False
        zona = dt_util.get_time_zone(self.hass.config.time_zone) or REFERENCE_TZ
        ahora = dt_util.utcnow()
        hoy = ahora.astimezone(REFERENCE_TZ).date()
        serie: dict[datetime, float] = {}
        for dia in (hoy, hoy + timedelta(days=1)):
            precios = self.historico.dia(dia)
            if precios is None:
                continue
            inicio = datetime.combine(dia, time(0), zona).astimezone(UTC_TZ)
            for i, pcb in enumerate(precios.pcb):
                serie[inicio + timedelta(hours=i)] = round(float(pcb) / 1000.0, PRICE_PRECISION)
        if not serie:
            return False
        semilla = EsiosApiData(
            sensors={KEY_PVPC: serie},
            availability={KEY_PVPC: False},
            data_source=self.api._data_source,  # aiopvpc va incluida en la integración
            last_update=ahora,
        )
        if not self.api.process_state_and_attributes(semilla, KEY_PVPC, ahora):
            return False
        self.data = semilla
        self._semilla = True
        self.update_interval = REINTENTO_SIN_PRECIOS
        return True

    def _log_api_fetch(self, api_data: EsiosApiData, now: datetime) -> None:
        """Log fetched API payload details when debug logging is enabled."""
        if not _LOGGER.isEnabledFor(logging.DEBUG):
            return

        fetched_keys = sorted(key for key, available in api_data.availability.items() if available)
        unavailable_keys = sorted(key for key, available in api_data.availability.items() if not available)
        indicator_ids = {key: SENSOR_KEY_TO_DATAID.get(key, "n/a") for key in fetched_keys}
        _LOGGER.debug(
            "PVPC API fetch source=%s private=%s at=%s fetched_keys=%s unavailable_keys=%s indicator_ids=%s",
            api_data.data_source,
            self.api.using_private_api,
            now.isoformat(),
            fetched_keys,
            unavailable_keys,
            indicator_ids,
        )

        for key in fetched_keys:
            series = api_data.sensors.get(key, {})
            if not series:
                _LOGGER.debug("PVPC API fetch series=%s points=0", key)
                continue
            first_ts = min(series)
            last_ts = max(series)
            min_price = min(series.values())
            max_price = max(series.values())
            data_id = self.api.sensor_attributes.get(key, {}).get("data_id")
            _LOGGER.debug(
                "PVPC API fetch series=%s data_id=%s points=%d first=%s last=%s min=%.5f max=%.5f",
                key,
                data_id,
                len(series),
                first_ts.isoformat(),
                last_ts.isoformat(),
                min_price,
                max_price,
            )

    # --- histórico de precios (PCB y TEU por hora) -----------------------------------

    async def async_cargar_historico(self) -> None:
        """Carga el histórico guardado (sin red): antes de la primera descarga de ESIOS, para
        que esta ya use el periodo publicado y para arrancar con él si ESIOS no responde.

        El periodo publicado (TEU) pasa a mandar sobre la regla en los días con precio.
        """
        tarifas = await self.hass.async_add_executor_job(Tarifas.empaquetadas)
        historico = HistoricoPrecios(self.hass, zona_de_tarifa(self.api.tariff), tarifas)
        await historico.async_cargar()
        self.historico = historico
        self.api.published_period = _en_hora_de_precios(historico.periodo_publicado)
        self._vigilar_tarifas()

    async def async_iniciar_historico(self) -> None:
        """Programa la actualización del histórico en segundo plano (y lo carga si falta).

        Un fallo del histórico no impide que funcionen los sensores de precio.
        """
        if self.historico is None:
            await self.async_cargar_historico()
        entry = self.config_entry
        entry.async_on_unload(
            async_track_time_interval(self.hass, self._async_tick_historico, INTERVALO_HISTORICO)
        )
        entry.async_create_background_task(
            self.hass, self.async_actualizar_historico(), f"{DOMAIN} histórico de precios"
        )

    async def _async_tick_historico(self, _now: datetime) -> None:
        self._vigilar_tarifas()
        await self.async_actualizar_historico()

    def _vigilar_tarifas(self) -> None:
        """Aviso si algún valor regulado de hoy pasó su fecha de revisión (`revisar_desde`): el
        motor lo sigue usando, pero la tabla puede no tener aún los valores del año nuevo. El descuento del
        bono solo cuenta si algún suministro lo tiene y, si es provisional, se dice cuál se aplica."""
        if self.historico is None:
            return
        tarifas = self.historico.tarifas
        con_bono = {
            DESCUENTO_DE_BONO.get(sub.data.get(CONF_BONO, ""))
            for sub in self.config_entry.subentries.values()
            if sub.subentry_type == SUBENTRY_SUMINISTRO
        }
        por_revisar = {
            c: v
            for c, v in tarifas.por_revisar(dt_util.now(REFERENCE_TZ).date()).items()
            if c not in DESCUENTO_DE_BONO.values() or c in con_bono
        }
        if not por_revisar:
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_TARIFAS)
            return
        desde = min(v.revisar_desde for v in por_revisar.values() if v.revisar_desde)
        lengua = idioma(self.hass.config.language)
        nombres = dict(NOMBRES_CONCEPTO[lengua])
        for c in con_bono & por_revisar.keys():
            if por_revisar[c].provisional:
                valor = por_revisar[c].valor * 100
                cifras = ".0f" if valor == int(valor) else ".1f"
                nombres[c] = DESCUENTO_PROVISIONAL[lengua].format(
                    nombre=nombres[c], valor=numero(valor, cifras, lengua)
                )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ISSUE_TARIFAS,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_TARIFAS,
            translation_placeholders={
                # Los valores son los del año que acaba el día antes de la revisión.
                "anio": str((desde - timedelta(days=1)).year),
                "desde": fecha(desde, lengua),
                "version": tarifas.version,
                "conceptos": ", ".join(nombres.get(c, c) for c in por_revisar),
            },
        )

    async def async_actualizar_historico(self) -> None:
        historico = self.historico
        if historico is None:
            return
        try:
            nuevos = await historico.async_actualizar(async_get_clientsession(self.hass), dt_util.utcnow())
        except Exception:
            _LOGGER.exception("Histórico de precios: error inesperado al actualizar")
            return
        if not nuevos:
            return
        _LOGGER.debug("Histórico de precios: %d días nuevos (%s…)", len(nuevos), nuevos[0])
        self._vigilar_periodos(historico, nuevos)
        # Con precios nuevos, la factura de cada suministro se recalcula.
        for facturacion in self.suministros.values():
            await facturacion.async_request_refresh()
        if self.data is not None and self.data.sensors.get(KEY_PVPC):
            # El periodo de las horas ya publicadas puede cambiar: se recalculan los atributos.
            self.api.process_state_and_attributes(self.data, KEY_PVPC, dt_util.utcnow())
            self.async_update_listeners()

    def _vigilar_periodos(self, historico: HistoricoPrecios, nuevos: list[date]) -> None:
        """Nivel 3 de DISENO §3.3: aviso si la regla y el TEU no coinciden y si el TEU no casa con
        la tabla de peajes (tabla desfasada).

        Se mira todo el histórico guardado, no solo los días nuevos: el relleno trae días viejos
        por tandas y una tanda que cuadra no debe borrar el aviso de otra que no. El de periodos
        se borra cuando ningún día guardado discrepa; el de la tabla, cuando los últimos
        `DIAS_AVISO_PEAJES` días publicados vuelven a casar (lo viejo no dice si la tabla de hoy
        está al día).
        """
        ceuta_melilla = self.api.tariff != TARIFFS[0]

        def _regla(inicio: datetime) -> str:
            return _price_period_key(inicio, ceuta_melilla)

        encontradas: list[tuple[datetime, str, str]] = []
        sin_casar: list[tuple[datetime, Decimal]] = []
        dias = historico.dias()
        recientes, nuevos_ = set(dias[-DIAS_AVISO_PEAJES:]), set(nuevos)
        for dia in dias:
            precios = historico.dia(dia)
            if precios is None:
                continue
            # Los mismos que usa la factura: calculados al incorporar el día, no se repiten aquí.
            periodos = historico.periodos_dia(dia)
            inicios = [i.astimezone(REFERENCE_TZ) for i in precios.inicios_utc()]
            del_dia = discrepancias(inicios, periodos, _regla)
            if dia in nuevos_:
                for inicio, regla, teu in del_dia:
                    _LOGGER.warning(
                        "Periodo de %s: la regla da %s y ESIOS aplicó %s; manda ESIOS",
                        inicio.strftime("%Y-%m-%d %H:%M"),
                        regla,
                        teu,
                    )
            encontradas += del_dia
            if dia in recientes:
                sin_casar += horas_sin_casar(dia, inicios, precios.teu, historico.tarifas)
        self._avisar_peajes(historico, sin_casar)
        if not encontradas:
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_PERIODOS)
            return
        lengua = idioma(self.hass.config.language)
        horas = ", ".join(
            f"{fecha(inicio, lengua, hora=True)} ({regla} → {teu})"
            for inicio, regla, teu in encontradas[-MAX_HORAS_EN_AVISO:]
        )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ISSUE_PERIODOS,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_PERIODOS,
            translation_placeholders={"total": str(len(encontradas)), "horas": horas},
        )

    def _avisar_peajes(self, historico: HistoricoPrecios, sin_casar: list[tuple[datetime, Decimal]]) -> None:
        """Aviso «tabla de peajes desfasada»: hay horas con TEU que no casan con ningún peaje."""
        if not sin_casar:
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_PEAJES)
            return
        _LOGGER.warning(
            "%d horas con un TEU que no casa con la tabla de peajes %s (la primera, %s: %s €/MWh): "
            "la tabla está desfasada",
            len(sin_casar),
            historico.tarifas.version,
            sin_casar[0][0].strftime("%Y-%m-%d %H:%M"),
            sin_casar[0][1],
        )
        lengua = idioma(self.hass.config.language)
        horas = ", ".join(
            f"{fecha(inicio, lengua, hora=True)} ({numero(teu, '', lengua)} €/MWh)"
            for inicio, teu in sin_casar[-MAX_HORAS_EN_AVISO:]
        )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ISSUE_PEAJES,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_PEAJES,
            translation_placeholders={
                "total": str(len(sin_casar)),
                "version": historico.tarifas.version,
                "horas": horas,
            },
        )
