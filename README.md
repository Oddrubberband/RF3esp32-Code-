# RF3 R41 Morse receive

[Build the receiver and display incoming keyed Morse](R41_START.md).

# RF3 R39

[Build both boards and run the adaptive ACK comparison](R39_START.md).

# RF3 R36 GPIO15-only low-battery latch

On the custom ESP PCB, five consecutive valid one-second pack readings below 20.400 V latch GPIO15 LOW. The firmware stores the trip across resets and continues normal ESP, radio, FEM, USB, Bluetooth and file-transfer operation while the hardware has power. BATTERY RESET restores GPIO15 after a fresh valid reading at or above 21.000 V. At startup a saved trip applies to GPIO15, and the ESP boots normally.

The R35 calibration and averaging are retained. Sensing takes place during naturally available quiet windows, including between file frames. Sustained transmission can defer a voltage decision. Sampling never stops a continuous carrier or forces a radio mode change to obtain a reading.

Check DIAG for RF3-R36-CUSTOM. STATUS reports gpio15_latched (stored/output latch state), power_good (commanded GPIO15 level), and battery_persisted (successful trip persistence). The legacy whole-radio battery_cutoff flag stays false so older clients can keep using RF operations. Field R36 displays the GPIO15 latch and supports its manual reset.

Run Build_Custom.cmd and, after a successful build, Flash_Custom_PCB.cmd on the custom board's USB programming port. The EBYTE peer can keep R30. If the external wiring cuts the ESP supply when GPIO15 goes low, continued operation requires another power source.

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
