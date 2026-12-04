# Receive Morse on RF3

Open PowerShell in the folder containing `Build_Both.cmd` and run the following command.

```powershell
.\Build_Both.cmd
```

After a successful build, disconnect the receiving board from its GUI COM port. Connect its USB programming port. For the 16 MB custom PCB, follow its usual FEM power sequence and run `.\Flash_Custom_PCB.cmd`. For the 4 MB EBYTE devboard, run `.\Flash_Devboard.cmd`. To receive in both directions, flash each board with its matching script. A board used only to send can keep its existing RF3 Morse firmware.

1. Open Field R41 on the receiving PC and connect over USB or outgoing Bluetooth. Check Diagnostics for RF3-R41-CUSTOM or RF3-R41-EBYTE.
2. Set both boards to channel 0. Click **Receive** on the receiver and open **Text and CW**.
3. On the sender, type **SOS 73** in the Morse field and click **Send Morse**.
4. Watch the receiving PC for letters as they arrive. After about 1.3 seconds of silence, the history should show **MORSE RX   SOS 73**. This is a bench acceptance check for each direction used.

The decoder measures carrier on/off times on the receiver using the RF3 sender's 120 ms dot. It rejects short glitches and abandons an incomplete read if sampling is interrupted. A completed Morse message has no packet CRC, source identity, or delivery ACK. In-band interference can resemble a keyed signal. Text history is local to the GUI.
