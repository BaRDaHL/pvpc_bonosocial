# Créditos

Este proyecto se apoya en el trabajo de otras personas. Gracias a todas.

| Quién | Proyecto | Licencia | Papel |
|---|---|---|---|
| Eugenio Panadero ([@azogue](https://github.com/azogue)) | [`aiopvpc`](https://github.com/azogue/aiopvpc) y la integración oficial [`pvpc_hourly_pricing`](https://www.home-assistant.io/integrations/pvpc_hourly_pricing/) | MIT / Apache-2.0 | Idea original del PVPC en Home Assistant |
| Álvaro Gutiérrez Romero ([@chiro79](https://github.com/chiro79)) | Comantenedor de `pvpc_hourly_pricing`, [`esios-api`](https://github.com/chiro79/esios-api) | — | Misma línea de trabajo |
| [privatecoder](https://github.com/privatecoder) | [`ha-pvpc-next`](https://github.com/privatecoder/ha-pvpc-next), [`pvpc-hourly-pricing-card`](https://github.com/privatecoder/pvpc-hourly-pricing-card) (fork), [`spanish-pvpc-holidays`](https://github.com/privatecoder/spanish-pvpc-holidays) | MIT / Apache-2.0 | Capa de precios incluida (PVPC Next 2.3.0, `aiopvpc`), referencia de festivos y compatibilidad de la tarjeta |
| Daniel Martín González ([@danimart1991](https://github.com/danimart1991)) | [`pvpc-hourly-pricing-card`](https://github.com/danimart1991/pvpc-hourly-pricing-card) | Apache-2.0 | Diseño de la tarjeta original; la nuestra está escrita de cero y acepta su configuración |
| [Pictogrammers](https://pictogrammers.com) | [Material Design Icons](https://pictogrammers.com/library/mdi/) | Apache-2.0 | Triángulos de mínimo y máximo de la tarjeta |
| Google LLC | [Lit](https://lit.dev) 3.2.1 | BSD-3-Clause | Empaquetado en la tarjeta, con su aviso de licencia |
| [Migux13](https://github.com/Migux13) | [`enchufado`](https://github.com/Migux13/enchufado) | MIT | Uso del simulador de la CNMC con la curva horaria (código propio) |
| [nuncaeslupus](https://github.com/nuncaeslupus) | [`comparador-luz-gas`](https://github.com/nuncaeslupus/comparador-luz-gas) | MIT | Parámetros de la API del comparador de la CNMC y respuesta grabada para los tests |
| [CNMC](https://comparador.cnmc.gob.es/) | Comparador oficial de ofertas de energía y simulador de facturas | — | Ofertas y segunda opinión |
| [Home Assistant](https://www.home-assistant.io/) | Plataforma y código de la integración oficial | Apache-2.0 | Base |
| [Red Eléctrica (REE) / ESIOS](https://www.esios.ree.es/) | Datos de precios | Reutilización con atribución | Fuente de datos |

## Contribuciones

Joan Montané ([@jmontane](https://github.com/jmontane)):

- Lectura de las facturas en catalán ([#2](https://github.com/BaRDaHL/pvpc_bonosocial/pull/2)).
- Margen de 1 kWh por el redondeo de la factura ([#3](https://github.com/BaRDaHL/pvpc_bonosocial/issues/3)).
- Idea de exportar las facturas guardadas ([#3](https://github.com/BaRDaHL/pvpc_bonosocial/issues/3)).

## Licencias

El código de terceros conserva su licencia y su aviso de copyright, con los cambios indicados, y se lista en [NOTICE](NOTICE).

Copyright del proyecto: © 2026 BaRDaHL.

---

# English

This project stands on the work of others. Thank you all.

| Who | Project | License | Role |
|---|---|---|---|
| Eugenio Panadero ([@azogue](https://github.com/azogue)) | [`aiopvpc`](https://github.com/azogue/aiopvpc) and the official [`pvpc_hourly_pricing`](https://www.home-assistant.io/integrations/pvpc_hourly_pricing/) integration | MIT / Apache-2.0 | Original idea of bringing PVPC to Home Assistant |
| Álvaro Gutiérrez Romero ([@chiro79](https://github.com/chiro79)) | `pvpc_hourly_pricing` co-maintainer, [`esios-api`](https://github.com/chiro79/esios-api) | — | Same line of work |
| [privatecoder](https://github.com/privatecoder) | [`ha-pvpc-next`](https://github.com/privatecoder/ha-pvpc-next), [`pvpc-hourly-pricing-card`](https://github.com/privatecoder/pvpc-hourly-pricing-card) (fork), [`spanish-pvpc-holidays`](https://github.com/privatecoder/spanish-pvpc-holidays) | MIT / Apache-2.0 | Price layer included (PVPC Next 2.3.0, `aiopvpc`), holiday reference and card config compatibility |
| Daniel Martín González ([@danimart1991](https://github.com/danimart1991)) | [`pvpc-hourly-pricing-card`](https://github.com/danimart1991/pvpc-hourly-pricing-card) | Apache-2.0 | Original card design; ours is written from scratch and accepts its config |
| [Pictogrammers](https://pictogrammers.com) | [Material Design Icons](https://pictogrammers.com/library/mdi/) | Apache-2.0 | Min/max triangles of the card |
| Google LLC | [Lit](https://lit.dev) 3.2.1 | BSD-3-Clause | Bundled in the card, with its license notice |
| [Migux13](https://github.com/Migux13) | [`enchufado`](https://github.com/Migux13/enchufado) | MIT | Using the CNMC bill simulator with the hourly curve (own code) |
| [nuncaeslupus](https://github.com/nuncaeslupus) | [`comparador-luz-gas`](https://github.com/nuncaeslupus/comparador-luz-gas) | MIT | CNMC comparator API parameters and recorded response for tests |
| [CNMC](https://comparador.cnmc.gob.es/) | Official energy offers comparator and bill simulator | — | Offers and second opinion |
| [Home Assistant](https://www.home-assistant.io/) | Platform and code of the official integration | Apache-2.0 | Base |
| [Red Eléctrica (REE) / ESIOS](https://www.esios.ree.es/) | Price data | Reuse with attribution | Data source |

## Contributions

Joan Montané ([@jmontane](https://github.com/jmontane)):

- Reading of bills in Catalan ([#2](https://github.com/BaRDaHL/pvpc_bonosocial/pull/2)).
- 1 kWh margin for bill rounding ([#3](https://github.com/BaRDaHL/pvpc_bonosocial/issues/3)).
- Idea of exporting the saved bills ([#3](https://github.com/BaRDaHL/pvpc_bonosocial/issues/3)).

## Licenses

Third-party code keeps its license and copyright notice, with changes stated, and is listed in [NOTICE](NOTICE).

Project copyright: © 2026 BaRDaHL.
