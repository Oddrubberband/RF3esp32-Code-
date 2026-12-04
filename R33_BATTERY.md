# R33 custom ESP32 voltage sensing and cutoff

Use the 16 MB RF3 custom PCB. The companion EBYTE board can keep R30. The GUI folder contains the Windows desktop application for the R33 custom / R30 EBYTE pair. The normal radio protocol and the R30 air-rate and ACK-group settings are retained.

## Build and install

1. Extract the whole ZIP to a short local folder. Open PowerShell in the extracted folder containing Build_Custom.cmd. Use the same installed PlatformIO setup that built R30.
2. Run `.\Build_Custom.cmd`. A successful build prints `rf3_custom_sense RF3-R33-CUSTOM` followed by the validated image hashes. It stages the bootloader, partition table, application and hash manifest in the custom-board folder. The kit ships as source and requires this build.
3. Disconnect the custom ESP in the GUI, close the serial monitor and use its USB programming port. Run `.\Flash_Custom_PCB.cmd`. Follow the existing manual BOOT and EN prompts. The normal upload preserves NVS and SPIFFS. A previously stored cutoff takes effect on the next boot.
4. Open `GUI\RF3Desktop.exe`, connect by USB or outgoing Bluetooth SPP, and check that HELLO or DIAG reports `RF3-R33-CUSTOM`.

## What the voltage means

At the user-reported bench setting, the steady GUI indicated 24.481 V, the supply was 23.000 V, and a meter measured 2.27 V at GPIO34 relative to ESP ground. Firmware subtracts 1.481 V from the historical table result in pack units, before calculating the one-second reading, four-interval average, charge estimate and cutoff. The original 41 unconnected-output measurements and their interpolation slopes are preserved. The new calibration also removes the legacy 0.100 V deduction used only for the charge estimate. STATUS sense_mv still reports the ESP ADC reading.

The original table maps a digital sense reading of 2.270 V to 20.812 V, whereas 24.481 V corresponds to approximately 2.670 V on that table. No simultaneous digital STATUS reading was found for the user's meter measurement. This distinction matters for confirming cutoff accuracy. One measured pack point cannot establish the error at 20.4 or 21 V.

## Averaging and latch behavior

The existing display sampling collects 64 ADC conversions per batch, 20 batches spaced 50 ms apart, in a one-second interval without TX. A normal valid interval is followed by 10 s of rest. The GUI displays its result immediately and displays the equal-weight mean of the latest four accepted intervals once four are available. A saturated ADC or more than 100 mV between the 9th and 56th sorted samples rejects a batch and its interval. A missed batch slot or TX overlap invalidates the interval. Invalid windows cannot count toward cutoff.

The latch uses each full-precision, corrected one-second result. Below 20.400 V it takes follow-up intervals without the normal rest and requires five consecutive low means. At exactly 20.400 V or higher the low count clears. On trip it requests radio and FEM shutdown, stores the trip in NVS and drives GPIO15 LOW. With USB powering the ESP it continues sensing. Reboot honors a stored trip before enabling GPIO15. BATTERY RESET on local USB or Bluetooth requires a fresh valid interval no more than 10 seconds old at or above 21.000 V. Recovery raises GPIO15, clears the stored trip and restores the radio. A failed radio restart requests shutdown again.

Traffic can postpone a quiet reading. During extended file transfer or listening, the firmware requests a quiet opportunity once a valid reading is overdue by five minutes, with an earlier retry after a low result. This pause can last up to six seconds during confirmation. Overdue continuous CW is stopped to allow sampling. A rejected measurement is unavailable protection evidence. The five-window count is a confirmation interval, not a worst-case time from an actual voltage drop.

## Bench confirmation

Use a controllable bench supply and independent power for the ESP console during cutoff. At steady 23.000 V capture `sense_mv`, `battery_interval_mv`, `battery_mv` and measure GPIO34 to ESP ground at the same time. Compare the first two displayed pack values once four intervals complete. With the radio in Standby, check points immediately above and below 20.400 V against the supply meter. Hold each setting until the GUI has accepted the required windows. Check GPIO15 physically, persistence across reset, refusal to reset below 21.000 V, and explicit BATTERY RESET after a fresh reading above 21.000 V. Use the meter to record the actual crossing voltages. Do not infer hardware cutoff accuracy from the host test results.

If bench readings still jump with the supply held steady, compare a per-batch trimmed mean (discard eight samples on each end and average the middle 48) against the existing mean on the same raw samples. Keep the four-interval mean for the display and the individual valid intervals for protection. The trimmed filter is a recommendation for characterization.

## Verification

All eight custom firmware translation units compiled and assembled to ESP32 target objects. Native tests exercised all 41 calibration knots, monotonicity, the new point, cutoff confirmation, invalid windows, storage failure, boot persistence and reset. A simulated production file-transfer quiet check latched after 5.040 seconds of sustained low input. The Windows GUI passed its host suite and packaged startup checks. The local ESP32 linker failed to start. Final image linking, flashing and physical measurements remain bench steps.
