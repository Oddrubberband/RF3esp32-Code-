# RF3 · Waveguide Wizards

**A 2.4 GHz field radio built for a Texas A&M electrical engineering capstone.** Two ESP32 stations move files over an nRF24L01+ packet link. A Windows desktop controls each station over USB or Bluetooth, while the custom radio board and Skyworks front end drive the antenna.

**[Download Field Desktop R42 for Windows](https://github.com/Oddrubberband/RF3esp32-Code-/releases/download/v2026.12.03-field/RF3-Field-R42-Windows-x64.zip)** · **[Get the R41 firmware pair](https://github.com/Oddrubberband/RF3esp32-Code-/releases/download/v2026.12.03-field/RF3-R41-Board-Firmware.zip)** · **[Read the operator manual](docs/field/RF3_Field_Desktop_User_Manual.pdf)**

![Outdoor field station with its laptop, battery and regulator, radio PCBs, and directional horn](docs/field/images/field-station.jpg)

*The team's outdoor station. From left to right: operator laptop, power subsystem, radio controller and front end, and directional horn.*

## Field results

| Test | Recorded result |
| --- | --- |
| 500 m line of sight | Both directions completed with matching file CRCs. The receivers recorded all 80,492 expected DATA packets across the two transfers. |
| First-try acknowledgments at 500 m | At least 77,806 of 80,492 DATA packets (96.66%) across those transfers at 1 Mb/s. |
| 1 km | Two files completed after the antenna change. Other attempts at this distance were incomplete. |
| Antenna-feed carrier power | 23.21 dBm (209 mW) from a 19.61 dBm analyzer reading and 3.60 dB of measured cable loss. |

[Inspect the measurements, aggregate packet counts and 2 km results](docs/field/RESULTS.md)

## Run a station

1. Extract the complete Windows ZIP and open **RF3Desktop.exe**. Choose **Practice.cmd** to explore the interface without a board.
2. Connect each PC to its own board. Select the USB COM port or its paired outgoing Bluetooth serial port.
3. Start on **channel 0**. Match the air rate and ACK mode at both ends. Start **Receive** on the destination, then send the file. For a reliable transfer, confirm receiver completion and the matching file CRC.

| Find your component | Source and reference |
| --- | --- |
| Windows operator interface · R42 | [Desktop source](field-desktop) · [Bench operation and CSV export](field-desktop/START-HERE.txt) |
| Custom 16 MB ESP32 · R41 | [Firmware](boards/custom-pcb-sense) · [Control-board pin map](hardware/controller/pin-map.png) |
| USB 4 MB ESP32 with EBYTE radio · R41 | [Firmware](boards/devboard-ebyte) · [Board setup](START_HERE.md) |
| Custom controller and nRF PCB | [Altium files, assembly photo, and as-built notes](hardware/README.md) |
| Release history and rollback | [Change log](CHANGELOG.md) · [R28 firmware](https://github.com/Oddrubberband/RF3esp32-Code-/releases/tag/v2026.11.25-field-r28) · [R24 desktop](https://github.com/Oddrubberband/RF3esp32-Code-/releases/tag/v2026.11.24-field-r24) |

[Build and test from source](docs/build_and_test.md) · [Browse all release assets](https://github.com/Oddrubberband/RF3esp32-Code-/releases/tag/v2026.12.03-field)
