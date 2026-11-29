# RF3 R30 firmware and desktop

Use [R30 bench instructions](R30_BENCH.md) to build both board profiles, select packet settings, run the optional SPI comparison and restore R28.

## Use the Windows GUI

Extract the whole Windows GUI package and open **RF3Desktop.exe**. Keep the `_internal` folder beside the executable. Open **Practice.cmd** to try the GUI without hardware. With hardware, open one GUI window per connected board and choose its USB COM port or outgoing Bluetooth serial port.

Select the same channel and file mode on both boards. Start **Receive** on the destination before sending. In **Reliable (ACK)** mode, look for peer completion and a matching CRC. In **No ACK** mode, sender completion reports that the local board finished sending. The SPIFFS page moves files between the PC and the attached board.

## Source layout

| Component | Source |
| --- | --- |
| R24 Field Desktop | [field-desktop](field-desktop) |
| R28 custom ESP32 PCB with external FEM and voltage sense | [boards/custom-pcb-sense](boards/custom-pcb-sense) |
| R28 USB ESP32 devboard with EBYTE SPI module | [boards/devboard-ebyte](boards/devboard-ebyte) |

R28 is a bench candidate. Its software checks cover the Reliable transfer changes. Over-the-air validation of R28 and a fix for the custom FEM TX issue are still pending. The root-level legacy firmware and the older USB FEM profile belong to the [November 20 release](https://github.com/Oddrubberband/RF3esp32-Code-/releases/tag/v2026.11.20-firmware-audit).
