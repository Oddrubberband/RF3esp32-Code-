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
        self.files = {}
        self.capacity = 1_350_000
        self.deleted = []
        self.incoming = bytearray()
        self.replies = []
        self.bluetooth = False
        self.transfers = 0
        self.sent_settings = []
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
            if parts[1] == "DELETE":
                name = bytes.fromhex(parts[2]).decode()
                assert s["state"] == "Standby"
                del self.files[name]
                self.deleted.append(name)
                payload = {"op": "delete", "name": name}
            else:
                offset = int(parts[2])
                files = [{"name": n, "size": size} for n, (size, crc) in sorted(self.files.items())]
                used = 10_000 + sum(f["size"] for f in files)
                assert used <= self.capacity
                payload = dict(op="list", offset=offset, capacity=self.capacity, used=used,
                               files=files[offset:offset+2], next=offset+2 if offset+2 < len(files) else None)
            reply = json.dumps({"storage": payload})
        elif command.startswith("DOWNLOAD BEGINHEX"):
            name = bytes.fromhex(parts[2]).decode()
            identity = self.files.get(name)
            reply = (f"DOWNLOAD READYHEX {parts[2]} {identity[0]} {identity[1]}"
                     if identity else "DOWNLOAD ERROR file_not_found_or_too_large")
        elif command == "DOWNLOAD CANCEL":
            reply = "DOWNLOAD CANCELLED"
        elif command.startswith("UPLOAD BEGINCREATE"):
            self.upload_name, self.upload_size, self.upload_crc = parts[2], int(parts[3]), parts[4]
            assert self.upload_name not in self.files
            self.incoming.clear()
            reply = "UPLOAD READY " + " ".join(parts[2:])
        elif command.startswith("UPLOAD DATA"):
            self.incoming.extend(bytes.fromhex(parts[3]))
            reply = f"UPLOAD ACK {parts[2]} {len(self.incoming)}"
        elif command == "UPLOAD END":
            assert self.incoming == bench.sample(self.upload_size)[0]
            self.files[self.upload_name] = (self.upload_size, self.upload_crc)
            reply = f"UPLOAD COMPLETE {self.upload_name} {self.upload_size} {self.upload_crc}"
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
            name = bytes.fromhex(parts[1]).decode()
            size,crc = self.files[name]
            assert parts[2:] == [str(size), crc]
            r = self.peer.state
            assert (s["channel"],s["air_rate_kbps"],s["ack_group"]) == (r["channel"],r["air_rate_kbps"],r["ack_group"])
            assert r["state"] == "RxListening" and not r["rx_no_ack"]
            assert s["power"] == r["power"]
            self.sent_settings.append((s["air_rate_kbps"], s["ack_group"], s["power"]))
            self.transfers += 1
            tid = f"{self.transfers + (256 if 'EBYTE' in self.build else 0):08X}"
            s.update(tx_state="Completed", tx_id=tid, tx_error="none", tx_bytes=f"{size}/{size}",
                     tx_no_ack=False, tx_file=name, selected=name, tx_retries=2,
                     peer_complete=True, tx_crc32=crc)
            received = f"rx_{tid}.bin"
            if received in self.peer.files:
                received = f"rx_{tid}_001.bin"
            self.peer.files[received] = (size, crc)
            r.update(rx_state="Completed", rx_id=tid, rx_error="none", rx_bytes=f"{size}/{size}",
                     rx_seq=f"{(size+19)//20}/{(size+19)//20}", rx_crc32=crc, rx_last=received)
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
        if self.bluetooth:
            if key == "HELLO":
                reply = json.dumps(dict(rf3_protocol=1, build=self.build))
            elif key == "STATUS":
                self.replies.append(b"OK STATUS\r\n")
            elif key in {"STANDBY", "STOP", "RX", "RXNOACK", "CHANNEL", "POWER", "RATE", "ACKGROUP"}:
                # R30 SPP emits an acknowledgement followed by a snapshot. Make the
                # queued snapshot distinguishable from the subsequent solicited one.
                self.replies.append(("OK " + command + "\r\n").encode())
                reply = json.dumps(dict(s, air_rate_kbps=0, state="Unavailable"))
        self.replies.append((reply + "\n").encode())


class TestBench(unittest.TestCase):
    def setUp(self):
        self.ports = [VirtualPort(build) for build in ("RF3-R30-CUSTOM", "RF3-R30-EBYTE")]
        a,b = self.ports
        a.peer, b.peer = b,a
        b.files["keep.bin"] = (8192, bench.sample(8192)[1])
        b.state.update(power=1, rx_no_ack=True, state="RxListening")
        with patch.object(bench.serial, "Serial", side_effect=self.ports):
            self.boards = [bench.Board(port) for port in ("COM1","COM2")]
        self.stop = threading.Event()

    def exercise(self, endpoint):
        with tempfile.TemporaryDirectory() as folder:
            messages = []
            path = bench.run_matrix(self.boards[0], endpoint, 2, self.stop, messages.append, folder)
            with path.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 64*len(bench.SIZES))
            self.assertEqual({r["file_bytes"] for r in rows}, {str(n) for n in bench.SIZES})
            for port in self.ports:
                self.assertGreater(len(port.deleted), 0)
                self.assertEqual(set(port.files), {"keep.bin"} if port is self.ports[1] else set())
            for port in self.ports:
                sent = [r for r in rows if r["sender"] == port.build]
                self.assertEqual([(int(r["air_kbps"]), int(r["ack_group"]), int(r["power_level"]))
                                  for r in sent], port.sent_settings)
                expected = [(rate, group, level) for level in range(4)
                            for rate in (250, 1000) for group in (1, 3)]
                self.assertCountEqual(port.sent_settings, expected * (2*len(bench.SIZES)))
            self.assertEqual({r["result"] for r in rows}, {"Verified"})
            self.assertEqual(len({r["transfer_id"] for r in rows}),64*len(bench.SIZES))
            self.assertTrue(any("vs 250/1" in msg for msg in messages))
        for device in (self.boards[0],endpoint):
            device.restore()
        for port in self.ports:
            self.assertEqual((port.state["selected"],port.state["power"],port.state["channel"],
                              port.state["ack_group"],port.state["air_rate_kbps"]),
                             ("original.bin",2 if port is self.ports[0] else 1,76,1,1000))
        self.assertEqual(self.ports[1].state["state"],"RxListening")
        self.assertTrue(self.ports[1].state["rx_no_ack"])

    def test_local_matrix(self):
        self.exercise(self.boards[1])

    def test_live_view_distinguishes_receipt_from_verification(self):
        tx = dict(tx_bytes="8192/8192", tx_state="Sending", tx_retries=4, tx_window_last=6,
                  tx_window_peak=12, tx_repair_frames=3)
        rx = dict(rx_bytes="4096/8192", rx_state="Receiving")
        detail, percent = bench.transfer_view(tx, rx, 8192, 4, 0)
        self.assertEqual(percent, 50)
        for value in ("4 s elapsed", "1.00 KiB/s", "estimated 4 s left", "Retries 4",
                      "Last ACK window 6", "Peak window 12", "Repair frames 3"):
            self.assertIn(value, detail)
        detail, percent = bench.transfer_view(tx, {}, 8192, 20, 16)
        self.assertEqual(percent, -1)
        self.assertIn("16 s without byte progress", detail)
        self.assertNotIn("estimated", detail)
        rx["rx_bytes"] = "8192/8192"
        self.assertIn("awaiting delivery and CRC", bench.transfer_view(tx, rx, 8192, 5, 0)[0])

    def test_live_matrix_waits_for_matching_receiver(self):
        from itertools import count
        sender, receiver = self.boards
        send, read_rx = sender.send, receiver.status
        pending = []
        views = []
        def start():
            send()
            pending.extend(("old", "partial"))
        def status():
            state = read_rx()
            if pending:
                if pending.pop(0) == "old":
                    state.update(rx_id="FFFFFFFF", rx_bytes="8192/8192")
                else:
                    state.update(rx_state="Receiving", rx_bytes="4096/8192")
            return state
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(bench, "PRESETS", ((250, 1, 0),)),
            patch.object(bench, "SIZES", (8192,)),
            patch.object(sender, "send", start),
            patch.object(receiver, "status", status),
            patch.object(self.stop, "wait"),
            patch.object(bench.time, "perf_counter", side_effect=count(0, 1)),
        ):
            bench.run_matrix(sender, receiver, 1, self.stop, lambda _: None, folder,
                             on_view=lambda *view: views.append(view))
        radio = [(detail, p) for title, detail, p in views if "TX 1/2" in title and " s elapsed" in detail]
        self.assertEqual([p for _, p in radio], [-1, 50])
        self.assertIn("RX awaiting report", radio[0][0])
        self.assertIn("4,096/8,192 B", radio[1][0])
        self.assertTrue(any("TX 2/2" in title and "Verified" in detail for title, detail, _ in views))

    def enable_bluetooth(self, endpoint):
        self.ports[endpoint].bluetooth = True
        self.boards[endpoint].bluetooth = True

    def test_window_suite_and_restore(self):
        for port, build in zip(self.ports, ("RF3-R39-CUSTOM", "RF3-R39-EBYTE")):
            port.build = build
        self.ports[0].state["ack_group"] = 0
        messages = []
        with tempfile.TemporaryDirectory() as folder:
            path = bench.run_matrix(*self.boards, 1, self.stop, messages.append, folder, suite="windows")
            with path.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 10*len(bench.SIZES))
        self.assertEqual({r["result"] for r in rows}, {"Verified"})
        self.assertTrue(any("vs 1000/3" in msg for msg in messages))
        for port in self.ports:
            self.assertEqual(port.sent_settings, [p for p in bench.WINDOW_SETTINGS for _ in bench.SIZES])
        for device in self.boards:
            device.restore()
        self.assertEqual(self.ports[0].state["ack_group"], 0)

    def test_window_suite_refuses_legacy_before_preparing(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(bench.BenchError, "R39"):
            bench.run_matrix(*self.boards, 1, self.stop, lambda _: None, folder, suite="windows")
        self.assertFalse(any(d.changed for d in self.boards))

    def test_r33_custom_wireless_matrix(self):
        self.ports[0].build = "RF3-R33-CUSTOM"
        self.enable_bluetooth(0)
        self.exercise(self.boards[1])

    def test_r34_custom_wireless_matrix(self):
        self.ports[0].build = "RF3-R34-CUSTOM"
        self.enable_bluetooth(0)
        self.exercise(self.boards[1])

    def test_r35_custom_wireless_matrix(self):
        self.ports[0].build = "RF3-R35-CUSTOM"
        self.enable_bluetooth(0)
        self.exercise(self.boards[1])

    def test_r36_custom_wireless_matrix(self):
        self.ports[0].build = "RF3-R36-CUSTOM"
        self.ports[0].state.update(gpio15_latched=True, battery_cutoff=False, power_good=False)
        self.enable_bluetooth(0)
        self.exercise(self.boards[1])

    def test_mixed_matrix(self):
        self.enable_bluetooth(0)
        self.exercise(self.boards[1])

    def test_wireless_rejects_older_firmware(self):
        self.enable_bluetooth(0)
        self.ports[0].build = "RF3-EBYTE-R1-20261121"
        with self.assertRaisesRegex(bench.BenchError, "require R30"):
            self.boards[0].identify()
        self.assertFalse(self.boards[0].changed)

    def test_two_pc_matrix(self):
        self.paired_matrix(False)

    def test_two_pc_window_comparison(self):
        self.paired_matrix(True)

    def test_two_pc_live_upload_after_failed_outbound_leg(self):
        self.paired_matrix(True, fail_outbound=True)

    def paired_matrix(self, windows, fail_outbound=False):
        self.enable_bluetooth(0)
        self.enable_bluetooth(1)
        address = queue.Queue()
        errors = []
        peer_views = []
        def receiver():
            try:
                arm(self.boards[1], "127.0.0.1", self.stop, address.put, lambda _: None,
                    (lambda *view: peer_views.append(view)) if windows else None)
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
                if windows:
                    self.ports[0].build, self.ports[1].build = "RF3-R39-CUSTOM", "RF3-R39-EBYTE"
                    coordinator_views = []
                    def display(*view):
                        coordinator_views.append(view)
                        peer.set_view(*view)
                    if fail_outbound:
                        first_sender = self.boards[0]
                        send = first_sender.send
                        def fail_once():
                            first_sender.send = send
                            raise bench.BenchError("Simulated TX start failure")
                        mocks.enter_context(patch.object(first_sender, "send", fail_once))
                    with tempfile.TemporaryDirectory() as folder:
                        path = bench.run_matrix(self.boards[0], peer, 1, self.stop, lambda _: None, folder,
                                                suite="windows", on_view=display)
                        with path.open(encoding="utf-8-sig", newline="") as f:
                            rows = list(csv.DictReader(f))
                        self.assertEqual(len(rows), 10*len(bench.SIZES))
                        if fail_outbound:
                            self.assertEqual(rows[0]["result"], "Failed")
                            for views in (coordinator_views, peer_views):
                                self.assertTrue(any("TX 2/50" in title and "8,192/8,192 bytes" in detail
                                                    for title, detail, _ in views))
                        self.assertTrue(all(r["result"] == "Verified" for r in rows[int(fail_outbound):]))
                    self.boards[0].restore()
                    peer.restore()
                    self.assertTrue(any("TX 1/50" in title and "Uploading" in detail for title, detail, _ in peer_views))
                    self.assertTrue(any("TX 50/50" in title and "Verified" in detail and p == 100
                                        for title, detail, p in peer_views))
                else:
                    self.exercise(peer)
            finally:
                peer.close()
                self.stop.set()
                thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_transfer_can_progress_for_longer_than_150_seconds(self):
        from itertools import count
        original_confirmed = bench.confirmed
        observations = {}
        def delayed(tx, rx, prior_tx, prior_rx,size,crc,name):
            key = tx["tx_id"]
            n = observations[key] = observations.get(key, 0) + 1
            if n < 3:
                tx["tx_bytes"] = rx["rx_bytes"] = f"{n * 20}/{size}"
                return False
            return original_confirmed(tx, rx, prior_tx, prior_rx,size,crc,name)
        with tempfile.TemporaryDirectory() as folder, patch.object(bench, "confirmed", delayed), patch.object(
            bench.time, "perf_counter", side_effect=count(0, 80)
        ), patch.object(self.stop, "wait"):
            path = bench.run_matrix(*self.boards, 1, self.stop, lambda msg: None, folder)
            with path.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 32*len(bench.SIZES))
            self.assertTrue(all(r["result"] == "Verified" and float(r["seconds"]) > 150 for r in rows))
        for board in self.boards:
            board.restore()

    def test_cleanup_preserves_older_copies_and_collision_names(self):
        board = self.boards[1]
        size = bench.SIZES[0]
        identity = (size, bench.sample(size)[1])
        original = "rx_12345678.bin"
        saved = "rx_12345678_001.bin"
        port = self.ports[1]
        port.files[original] = identity
        board.identify()
        board.prepare(1)
        board.begin_pair(size)
        board.prior_rx_id = "00000001"
        board.expect_receive("12345678")
        port.state.update(rx_id="12345678", rx_state="Completed", rx_last=saved,
                          rx_crc32=identity[1], rx_bytes=f"{size}/{size}")
        port.files[saved] = identity
        board.clean_pair()
        self.assertEqual(port.deleted, [saved])
        self.assertEqual(port.files[original], identity)
        board.restore()

    def test_insufficient_storage_leaves_other_files_and_reports_shortfall(self):
        board = self.boards[0]
        port = self.ports[0]
        port.capacity = 300_000
        port.files["rx_00000001.bin"] = (8192, bench.sample(8192)[1])
        board.identify()
        board.prepare(1)
        board.begin_pair(1000000)
        with self.assertRaisesRegex(bench.BenchError, "1,266,384 needed"):
            board.stage()
        board.clean_pair()
        self.assertFalse(port.deleted)
        self.assertFalse(port.incoming)
        board.restore()

    def test_external_replacement_preserved_and_cleanup_stops(self):
        board = self.boards[0]
        port = self.ports[0]
        board.identify()
        board.prepare(1)
        board.begin_pair(8192)
        name = board.stage()
        port.files[name] = (8192, "12345678")
        with self.assertRaisesRegex(bench.BenchError,"identity changed"):
            board.clean_pair()
        self.assertFalse(port.deleted)
        self.assertEqual(port.files[name][1], "12345678")

    def test_resumable_receive_is_preserved(self):
        self.ports[0].state.update(rx_state="Failed", rx_error="timeout", rx_id="00000001")
        with self.assertRaisesRegex(bench.BenchError, "can resume"):
            self.boards[0].identify()
        self.assertFalse(self.boards[0].changed)

    def test_run_button_launches_worker_and_writes_csv(self):
        import os
        from types import SimpleNamespace
        from PySide6.QtCore import QEventLoop, QTimer
        from PySide6.QtWidgets import QApplication, QWidget
        from rf3_gui.app.state_model import DeviceSnapshot
        from rf3_gui.ui.bench_dialog import BenchDialog
        app = QApplication.instance() or QApplication([])
        window = QWidget()
        peer = SimpleNamespace(address="C8:2E:18:F0:12:76", name="RF3 devboard", transport="bluetooth")
        window._controller = SimpleNamespace(selected_device=peer, devices=[peer], snapshot=DeviceSnapshot())
        ports = [
            SimpleNamespace(device="COM1", description="USB UART", hwid="USB"),
            SimpleNamespace(device="COM10", description="Bluetooth", hwid="BTHENUM\\X&000000000000_0"),
            SimpleNamespace(device="COM12", description="Bluetooth", hwid="BTHENUM\\X&C82E18F01276_0"),
        ]
        self.ports[0].bluetooth = True
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, RF3_LOG_DIR=folder), patch(
            "rf3_gui.ui.bench_dialog.comports", return_value=ports
        ), patch.object(bench.serial, "Serial", side_effect=self.ports):
            dialog = BenchDialog(window)
            self.assertEqual(dialog.port.currentData(), "COM12")
            self.assertIn("RF3 devboard", dialog.port.currentText())
            self.assertEqual(dialog.port.findData("COM10"), -1)
            self.assertEqual(dialog.second.currentData(), "COM1")
            self.assertEqual(dialog.suite.currentData(), "quick")
            dialog.repeats.setValue(1)
            dialog.start.click()
            self.assertIsNotNone(dialog.worker)
            loop = QEventLoop()
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(dialog.cancel_run)
            dialog.worker.finished.connect(loop.quit)
            timer.start(60_000)
            loop.exec()
            timer.stop()
            self.assertIsNone(dialog.worker)
            with next(Path(folder).glob("*.csv")).open(encoding="utf-8-sig", newline="") as results:
                rows = list(csv.DictReader(results))
            self.assertEqual([(int(row["file_bytes"]), row["sender"]) for row in rows],
                             [(size, port.build) for size in (131072, 1000000) for port in self.ports])
            for row in rows:
                self.assertEqual((row["air_kbps"], row["ack_group"], row["power_level"], row["result"]),
                                 ("250", "1", "0", "Verified"))
            self.assertEqual([set(port.files) for port in self.ports], [set(), {"keep.bin"}])
            self.assertIn("Session finished.", dialog.output.toPlainText())
            self.assertIn("TX 4/4 Verified", dialog.output.toPlainText())
            self.assertEqual(dialog.tx_title.text(), "Session finished.")
            self.assertTrue(dialog.start.isEnabled())
            dialog.close()
        window.close()
