# RF3 R30 bench update

The firmware IDs are `RF3-R30-CUSTOM` (16 MB custom PCB with SE2436L FEM) and `RF3-R30-EBYTE` (4 MB USB devboard). The Windows desktop reports `RF3-FIELD-R30`. Both boards start at 250 kbps with one ACK per DATA packet and use 1 MHz SPI in the standard build. R28 with the R24 GUI remains the designated fallback.

## Build and flash

The distribution includes an executable Windows GUI and buildable firmware source for both boards. The local Windows build environment could compile the target application objects but could not link flashable ESP32 binaries. Build on the bench PC with the existing PlatformIO installation.

From the extracted RF3-R30 folder in PowerShell, build both boards and wait for both R30 image manifests.

```powershell
.\Build_Both.cmd
```

Close the board's GUI connection before flashing. Keep the independent FEM supply off during custom-board flashing, reset, and startup, following the R28 bench procedure. Run each matching launcher, choose the correct programming COM port and follow the BOOT/EN prompts.

```powershell
.\boards\custom-pcb-sense\Flash_Custom_PCB.cmd
.\boards\devboard-ebyte\Flash_Devboard.cmd
```

Open `GUI\RF3Desktop.exe` on each endpoint's PC. Confirm the matching R30 board ID. Use `GUI\Practice.cmd` for software-only practice.

## Air rate and ACK groups

1. Put both endpoints in Standby. On the Radio Controls page, set the same channel and air rate on both boards. **Set rate** applies 250 kbps, 1 Mbps, or 2 Mbps. Check each board's displayed readback. The higher rates still require bidirectional FEM verification.
2. Under **Reliable ACKs**, select **Per packet** at both ends for the normal transfer. For the experimental mode, select **Grouped ×3** and click **Set ACKs** on both boards. Inspect both readbacks. Choose **Reliable (ACK)** in the file-transfer controls. A mismatch leaves the file handshake unconfirmed. The group setting applies to reliable files only.
3. Start Receive on the destination and send a known file. In grouped mode the sender transmits up to three sequential DATA frames before listening for a cumulative response. A missing frame or missing reply causes bounded retransmission of that window. The receiver accepts each unique DATA packet once and verifies the complete file CRC32 before publication. The final window can contain one or two packets.
4. For a bench comparison, start at 250 kbps, per-packet ACK, 1 MHz SPI, custom FEM on ANT1. Use the same file and placement in both directions. First compare air rates with per-packet ACKs. Then compare ACK modes at one verified rate. Export TX and RX CSVs and record time to CRC-confirmed completion. Keep the known 690,950-byte file and expected CRC32 `83F31F95` as a repeatable case.

The equivalent local console commands are `RATE 250`, `RATE 1000`, `RATE 2000`, `ACKGROUP 1`, and `ACKGROUP 3`. Read back settings with `STATUS` while in Standby. A board reset restores startup settings.

## Reports and optional SPI experiment

Directional CSV status rows include air rate, ACK group, early DATA retries, response-timeout retries, transport retries, peer-NACK retries, final attempted DATA sequence (zero based) and direction-specific terminal error when available. The four retry categories count scheduled or issued retries; the aggregate includes grouped-window repeat attempts. No-ACK progress displays **Sending recovery passes** after all unique bytes have been sent.

To compare the ESP32-to-radio SPI clock after the standard build works, build with `.\Build_Both.cmd --spi-mhz 2` and flash the newly staged images. The matching board image manifests record `SpiClockMHz`. Run `.\Build_Both.cmd --spi-mhz 1` to stage standard-speed images again. Changing SPI does not select a different air rate.

## Fallback

Use the verified `RF3-R28-Baseline-Recovery-20261128.zip` and its `RESTORE.md` for both boards and the R24 desktop. The release tag for that firmware is `v2026.11.25-field-r28`, source commit `81cca54ce250d14f351f0e2401ab3ab48517a519`.
