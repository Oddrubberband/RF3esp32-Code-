"""Exercise the GUI worker's serial command path and the paired LAN session without RF hardware."""
import csv
import json
import queue
import tempfile
import threading
import unittest
import socket
from pathlib import Path
from contextlib import ExitStack
from unittest.mock import MagicMock
from unittest.mock import patch

from rf3_gui.app import bench
from rf3_gui.app.bench_link import Peer, arm


class VirtualPort:
    def __init__(self, build):
        self.build = build
        self.peer = None
        self.file = None
        self.incoming = bytearray()
        self.replies = []
        self.transfers = 0
        self.state = dict(state="Standby", loop="None", tx_state="Idle", rx_state="Idle",
                          tx_id="00000000", rx_id="00000000", test_mode=False,
                          host_stored_tx=True, file_guard=True, selected="original.bin",
                          channel=76, power=2, air_rate_kbps=1000, ack_group=1, rx_no_ack=False)

    def open(self):
        pass

    def close(self):
        pass

    def read_until(self, *args):
        return self.replies.pop(0)

    def write(self, raw):
        command = raw.decode("ascii").strip()
        parts = command.split()
        key = parts[0]
        s = self.state
        if key == "HELLO":
            reply = json.dumps(dict(rf3_protocol=1, build=self.build, usb_host_sync=True))
        elif key == "STATUS":
            reply = json.dumps(s)
        elif key == "STANDBY":
            s["state"] = "Standby"
            reply = f"Radio is in standby on channel {s['channel']}"
        elif key == "STORAGE":
            reply = json.dumps({"storage": {"op":"list", "capacity":2000000, "used":10000}})
        elif command.startswith("DOWNLOAD BEGINHEX"):
            reply = (f"DOWNLOAD READYHEX {bench.NAME.encode().hex()} {bench.SIZE} {self.file}"
                     if self.file else "DOWNLOAD ERROR file_not_found_or_too_large")
        elif command == "DOWNLOAD CANCEL":
            reply = "DOWNLOAD CANCELLED"
        elif command.startswith("UPLOAD BEGINCREATE"):
            self.incoming.clear()
            reply = "UPLOAD READY " + " ".join(parts[2:])
        elif command.startswith("UPLOAD DATA"):
            self.incoming.extend(bytes.fromhex(parts[3]))
            reply = f"UPLOAD ACK {parts[2]} {len(self.incoming)}"
        elif command == "UPLOAD END":
            assert self.incoming == bench.PAYLOAD
            self.file = bench.CRC_TEXT
            reply = f"UPLOAD COMPLETE {bench.NAME} {bench.SIZE} {self.file}"
        elif key == "CHANNEL":
            s["channel"] = int(parts[1])
            s["power"] = 0
            reply = f"Radio reinitialized on channel {parts[1]}"
        elif key == "POWER":
            s["power"] = int(parts[1])
            reply = f"Packet TX power set to {parts[1]} on channel {s['channel']}"
        elif key in ("ACKGROUP","RATE"):
            s["ack_group" if key == "ACKGROUP" else "air_rate_kbps"] = int(parts[1])
            reply = "OK " + command
        elif key in ("RX", "RXNOACK"):
            s.update(state="RxListening", rx_no_ack=key == "RXNOACK")
            reply = f"RX listening on channel {s['channel']}"
        elif key == "TXHEX":
            assert parts[2:] == [str(bench.SIZE), bench.CRC_TEXT]
            assert self.file == bench.CRC_TEXT
            r = self.peer.state
            assert (s["channel"],s["air_rate_kbps"],s["ack_group"]) == (r["channel"],r["air_rate_kbps"],r["ack_group"])
            assert r["state"] == "RxListening" and not r["rx_no_ack"]
            self.transfers += 1
            tid = f"{self.transfers + (256 if 'EBYTE' in self.build else 0):08X}"
            s.update(tx_state="Completed", tx_id=tid, tx_error="none", tx_bytes="8192/8192",
                     tx_no_ack=False, tx_file=bench.NAME, selected=bench.NAME, tx_retries=2,
                     peer_complete=True, tx_crc32=bench.CRC_TEXT)
            r.update(rx_state="Completed", rx_id=tid, rx_error="none", rx_bytes="8192/8192",
                     rx_seq="410/410", rx_crc32=bench.CRC_TEXT)
            reply = "OK " + command
        elif key == "STOP":
            reply = ("Radio is already in standby." if s["state"] == "Standby"
                     else "Stop complete. Radio is in standby.")
            s["state"] = "Standby"
        elif key == "SELECTHEX":
            s["selected"] = bytes.fromhex(parts[1]).decode()
            reply = "OK " + command
        else:
            raise AssertionError(command)
        self.replies.append((reply + "\n").encode())


class TestBench(unittest.TestCase):
    def setUp(self):
        self.ports = [VirtualPort(build) for build in sorted(bench.BUILDS)]
        a,b = self.ports
        a.peer, b.peer = b,a
        b.file = bench.CRC_TEXT
        b.state.update(rx_no_ack=True, state="RxListening")
        with patch.object(bench.serial, "Serial", side_effect=self.ports):
            self.boards = [bench.Board(port) for port in ("COM1","COM2")]
        self.stop = threading.Event()

    def exercise(self, endpoint):
        with tempfile.TemporaryDirectory() as folder:
            messages = []
            path = bench.run_matrix(self.boards[0], endpoint, 2, self.stop, messages.append, folder)
            with path.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 16)
            self.assertEqual({r["result"] for r in rows}, {"Verified"})
            self.assertEqual(len({r["transfer_id"] for r in rows}),16)
            self.assertTrue(any("vs 250/1" in msg for msg in messages))
        for device in (self.boards[0],endpoint):
            device.restore()
        for port in self.ports:
            self.assertEqual((port.state["selected"],port.state["power"],port.state["channel"],
                              port.state["ack_group"],port.state["air_rate_kbps"]),
                             ("original.bin",2,76,1,1000))
        self.assertEqual(self.ports[1].state["state"],"RxListening")
        self.assertTrue(self.ports[1].state["rx_no_ack"])

    def test_local_matrix(self):
        self.exercise(self.boards[1])

    def test_two_pc_matrix(self):
        address = queue.Queue()
        errors = []
        def receiver():
            try:
                arm(self.boards[1], "127.0.0.1", self.stop, address.put, lambda _: None)
            except Exception as exc:
                errors.append(exc)
            finally:
                self.boards[1].restore()
        thread = threading.Thread(target=receiver, daemon=True)
        # Exercise the real framing/pairing/RPC, substituting only the socket byte streams.
        class Stream:
            def __init__(self):
                self.inbox = queue.Queue()
            def sendall(self, data):
                self.partner.inbox.put(data)
            def recv(self, size):
                try:
                    return self.inbox.get(timeout=.4)
                except queue.Empty:
                    raise socket.timeout()
            def settimeout(self, timeout):
                pass
            def close(self):
                self.partner.inbox.put(b"")
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                self.close()
        client, server = Stream(), Stream()
        client.partner, server.partner = server, client
        listener = MagicMock()
        listener.__enter__.return_value = listener
        listener.getsockname.return_value = ("127.0.0.1", 12345)
        listener.accept.return_value = (server, None)
        with ExitStack() as mocks:
            mocks.enter_context(patch("rf3_gui.app.bench_link.socket.socket", return_value=listener))
            mocks.enter_context(patch("rf3_gui.app.bench_link.socket.create_connection", return_value=client))
            thread.start()
            peer = Peer(address.get(timeout=5), self.stop)
            try:
                self.exercise(peer)
            finally:
                peer.close()
                self.stop.set()
                thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_existing_different_file_is_preserved(self):
        device = self.boards[0]
        self.ports[0].file = "12345678"
        device.identify()
        with self.assertRaisesRegex(bench.BenchError, "different contents"):
            device.prepare(1)
        device.restore()
        self.assertEqual(self.ports[0].file, "12345678")
        self.assertFalse(self.ports[0].incoming)


    def test_resumable_receive_is_preserved(self):
        self.ports[0].state.update(rx_state="Failed", rx_error="timeout", rx_id="00000001")
        with self.assertRaisesRegex(bench.BenchError, "can resume"):
            self.boards[0].identify()
        self.assertFalse(self.boards[0].changed)

    def test_run_button_launches_worker_and_writes_csv(self):
        import os
        from types import SimpleNamespace
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication, QWidget
        from rf3_gui.app.state_model import DeviceSnapshot
        from rf3_gui.ui.bench_dialog import BenchDialog
        app = QApplication.instance() or QApplication([])
        window = QWidget()
        window._controller = SimpleNamespace(selected_device=None, snapshot=DeviceSnapshot())
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, RF3_LOG_DIR=folder), patch(
            "rf3_gui.ui.bench_dialog.comports", return_value=[SimpleNamespace(device="COM1"), SimpleNamespace(device="COM2")]
        ), patch.object(bench.serial, "Serial", side_effect=self.ports):
            dialog = BenchDialog(window)
            dialog.repeats.setValue(1)
            dialog.start.click()
            self.assertIsNotNone(dialog.worker)
            for _ in range(200):
                QTest.qWait(10)
                if dialog.worker is None:
                    break
            self.assertIsNone(dialog.worker)
            self.assertEqual(len(next(Path(folder).glob("*.csv")).read_text(encoding="utf-8-sig").splitlines()), 9)
            self.assertIn("Session finished.", dialog.output.toPlainText())
            self.assertTrue(dialog.start.isEnabled())
            dialog.close()
        window.close()
