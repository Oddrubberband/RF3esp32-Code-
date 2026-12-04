# RF3 R39 adaptive ACK and Field Desktop

Build both board images on the bench PC from this directory:

```powershell
.\Build_Both.cmd
```

After the build succeeds, disconnect both boards from the GUI. Use each board's USB programming port with its matching launcher. Follow its BOOT/EN prompts and the existing custom-board FEM power sequence.

```powershell
.\Flash_Custom_PCB.cmd
.\Flash_Devboard.cmd
```

Confirm RF3-R39-CUSTOM on the 16 MB custom board and RF3-R39-EBYTE on the 4 MB devboard in HELLO. Extract the Field R39 Windows GUI on each PC and open RF3Desktop.exe.

In Standby choose a matching Reliable ACK setting on both boards. Fixed ×3 is the previous cumulative protocol. Fixed ×6/12/24 and Adaptive use selective receipt bitmaps and require R39 at both endpoints. In the console, ACKGROUP 0 selects Adaptive. Each new adaptive transmission starts at ×3. Eight clean windows trigger a larger trial. Four trial windows compare confirmed payload per elapsed time with the preceding window size. Repeated repairs cause a downshift, with a floor of one. The final file CRC and publication confirmation apply in every reliable mode.

Choose **Bench tests → ACK window comparison (R39)** for the five-window/five-file comparison. See field-desktop/START-HERE.txt for storage cleanup, paired operation and CSV fields.

## Reproduce the software checks

From the source directory on Windows with Python and MinGW g++ installed:

```powershell
python boards/custom-pcb-sense/tools/tests/test_grouped_link.py --selective --compiler C:/msys64/ucrt64/bin/g++.exe --output work/check-custom
python boards/devboard-ebyte/tools/tests/test_grouped_link.py --selective --compiler C:/msys64/ucrt64/bin/g++.exe --output work/check-ebyte
```

Use a fresh output folder for each test invocation. Omit --selective for the legacy fixed ×1/×3 cases. The GUI test suite runs from field-desktop/host_gui using Python 3.11 with host_gui/requirements.txt installed and QT_QPA_PLATFORM=offscreen. Run python -m unittest discover -s tests. The firmware folder contains source and local build launchers. Physical results for these new modes must come from the boards.
