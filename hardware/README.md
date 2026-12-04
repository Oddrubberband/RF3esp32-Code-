# Radio hardware

![Assembled RF3 custom ESP32 controller](../docs/field/images/controller.jpg)

| Board | Editable Altium documents | Field reference |
| --- | --- | --- |
| Custom ESP32 controller | [Schematic](controller/ESP32-controller.SchDoc) · [PCB](controller/ESP32PCB.PcbDoc) | [Connector and GPIO pin map](controller/pin-map.png) |
| Custom nRF24L01+ radio | [Schematic](radio/nRF24-radio.SchDoc) · [PCB](radio/nRF24-radio.PcbDoc) | [Radio and FEM in the enclosure](../docs/field/images/enclosure.jpg) |

The controller documents match the native files used for the November 25 connector map. The nRF documents match the November balun investigation. **The nRF PCB file contains the mirrored FL1 footprint.** The team restored operation on the field assembly by flipping the balun. A fabrication revision needs the footprint corrected and checked against the component's mounting view. The 23.21 dBm carrier measurement was taken at the antenna feed downstream of the front end.

## Radio connections

| Signal | Custom controller GPIO | EBYTE devboard GPIO |
| --- | ---: | ---: |
| CE | 17 | 27 |
| CSN | 27 | 5 |
| IRQ | 16 | 26 |
| SPI SCK / MOSI / MISO | 18 / 23 / 19 | 18 / 23 / 19 |

On the custom controller, CTX is GPIO32, CRX is GPIO33, CSD is GPIO26, CPS is GPIO25 and antenna select is GPIO21. The field assembly uses ANT1. GPIO34 senses the battery and GPIO15 drives the external latch. The nRF harness has its 3.3 V and ground wires disconnected at the controller connector. See the pin map for the as-wired connection. The EBYTE station uses its own module and board profile.

[Custom firmware pin definitions](../boards/custom-pcb-sense/platformio.ini) · [EBYTE firmware pin definitions](../boards/devboard-ebyte/platformio.ini)
