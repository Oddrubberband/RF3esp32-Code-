# Set up an RF3 station

[Download the field release](https://github.com/Oddrubberband/RF3esp32-Code-/releases/tag/v2026.12.03-field) or [open the illustrated desktop manual](docs/field/RF3_Field_Desktop_User_Manual.pdf).

## Choose the matching package

| Hardware or PC | Package | Expected identity |
| --- | --- | --- |
| Windows x64 PC | RF3-Field-R42-Windows-x64.zip | `RF3-FIELD-R42` in the connection log |
| 16 MB custom ESP32, custom nRF PCB and Skyworks FEM | RF3-R41-Board-Firmware.zip → Flash_Custom_PCB.cmd | `RF3-R41-CUSTOM` |
| 4 MB ESP32 devboard with EBYTE SPI module | RF3-R41-Board-Firmware.zip → Flash_Devboard.cmd | `RF3-R41-EBYTE` |

R42 changes the desktop quick bench. A board already running its matching R41 image can continue using it. The November 30 long-distance run used Desktop R42 on the local station and Desktop R41 on the peer. Both original Windows packages are in the release.

## Connect and transfer

Extract the desktop ZIP, keep `_internal` next to the executable, and open **RF3Desktop.exe**. Connect to the local board over USB or its outgoing Bluetooth serial port. Set both radios to channel 0, select the same air rate and ACK setting in Standby, and put the destination in **Receive**. Use **File transfer** to select the file and send it. In reliable mode, look for peer completion and matching CRC32. In No ACK mode, confirm reception at the other station.

![RF3 Field Desktop connection screen in practice mode](docs/field/images/desktop.png)

**Quick Bench** runs four transfers. It sends 128 KiB in both directions, then 1,000,000 bytes in both directions, using channel 0, 250 kbps, fixed ACK ×1 and power level 0. The full suites compare ACK windows, air rates and power levels. On two PCs, arm the receiver on the same LAN and pair the coordinator using the displayed address. Bench results are written on the coordinator under `%LOCALAPPDATA%\RF3\logs`, unless `RF3_LOG_DIR` is set. [Bench suites and CSV fields](field-desktop/START-HERE.txt)

## Install firmware over USB

Extract the complete firmware ZIP. The flash launchers use the PlatformIO Python environment and ESP32 esptool on Windows. If starting from source, install PlatformIO and build both targets with `.\Build_Both.cmd` before flashing. Disconnect that board from the GUI, connect its USB programming port, and run the matching launcher in PowerShell.

```powershell
.\Flash_Custom_PCB.cmd
# For the EBYTE station, use its own launcher
.\Flash_Devboard.cmd
```

Follow the selected launcher's power and BOOT/EN prompts. Keep the custom board's independent FEM supply off through flashing, reset and startup. The launcher checks the image hashes against the matching board manifest before writing. Reconnect and check the table's firmware ID in Diagnostics.

## Restore the bench baseline

For the previously tested R28 pair, use the [R28 board package](https://github.com/Oddrubberband/RF3esp32-Code-/releases/tag/v2026.11.25-field-r28) and [R24 desktop](https://github.com/Oddrubberband/RF3esp32-Code-/releases/tag/v2026.11.24-field-r24).
