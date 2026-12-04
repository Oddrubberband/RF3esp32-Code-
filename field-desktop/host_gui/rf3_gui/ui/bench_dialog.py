"""Operator controls for the R30 preset bench."""
import socket
import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)
from serial.tools.list_ports import comports

from rf3_gui.app.bench import ACTIVE_RX, Board, BenchError, run_matrix
from rf3_gui.app.bench_link import Peer, arm
from rf3_gui.device.serial_device import _is_bluetooth_port, _is_windows_incoming_bluetooth_port
from rf3_gui.device.windows_bluetooth import format_address, instance_address
from rf3_gui.app.state_model import ConnectionState, RadioState


class BenchWorker(QThread):
    message = Signal(str)
    pairing = Signal(str)
    live_view = Signal(str, str, int)

    def __init__(self, mode, port, other, repeats, bluetooth_ports, parent):
        super().__init__(parent)
        self.bluetooth_ports = bluetooth_ports
        self.mode = mode
        self.port = port
        self.other = other
        self.repeats = repeats
        self.cancel = threading.Event()
        self.suite = "quick"

    def run(self):
        devices = []
        outcome = "Session finished."
        try:
            local = Board(self.port, self.port in self.bluetooth_ports, self.cancel)
            devices.append((self.port, local))
            if self.mode == "receiver":
                local.identify()
                arm(local, self.other, self.cancel, self.pairing.emit, self.message.emit, self.live_view.emit)
            else:
                second = Board(self.other, self.other in self.bluetooth_ports, self.cancel) if self.mode == "local" else Peer(self.other, self.cancel)
                devices.append(("Other board", second))
                def display(title, detail, percent):
                    self.live_view.emit(title, detail, percent)
                    if isinstance(second, Peer):
                        second.set_view(title, detail, percent)

                run_matrix(local, second, self.repeats, self.cancel, self.message.emit,
                           suite=self.suite, on_view=display)
        except Exception as exc:
            outcome = f"Session stopped: {exc}"
        finally:
            self.live_view.emit("Restoring board settings", outcome, -1)
            for label, device in reversed(devices):
                try:
                    device.restore()
                except Exception as exc:
                    outcome += f" {label} restoration failed."
                    self.message.emit(f"{label}: could not confirm restoration ({exc}). Check this board.")
                finally:
                    try:
                        device.close()
                    except OSError as exc:
                        self.message.emit(f"{label}: {exc}")
            self.message.emit(outcome)
            self.live_view.emit(outcome, "", -1)


class BenchDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.controller = window._controller
        self.worker = None
        self.reconnect = None
        self.close_after = False
        self.setWindowTitle("Preset transfer bench")
        self.resize(740, 630)
        layout = QVBoxLayout(self)
        help_text = QLabel("Quick Bench sends 128 KiB and 1 MB (1,000,000 bytes) in both directions on channel 0 at 250 kbps, fixed ACK x1 and power 0. One repeat runs four transfers. The full power sweep and ACK comparison run 160 and 50 transfers per repeat.")
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        self.setup = QWidget()
        self.form = QFormLayout(self.setup)
        layout.addWidget(self.setup)
        self.mode = QComboBox()
        for label, key in (("Both boards on this PC", "local"), ("Two PCs - coordinator", "coordinator"),
                           ("Two PCs - receiver", "receiver")):
            self.mode.addItem(label, key)
        self.form.addRow("Setup", self.mode)
        self.suite = QComboBox()
        self.suite.addItem("Quick Bench (128 KiB and 1 MB)", "quick")
        self.suite.addItem("Power and rate sweep", "power")
        self.suite.addItem("ACK window comparison (R39)", "windows")
        self.form.addRow("Test suite", self.suite)
        self.port, self.second = QComboBox(), QComboBox()
        self.bluetooth_ports = set()
        self.port_by_address = {}
        selected = self.controller.selected_device
        peers = {device.address.upper(): device.name for device in self.controller.devices
                 if device.transport == "bluetooth"}
        for port in sorted(comports(), key=lambda item: item.device):
            hwid = port.hwid or ""
            desc = port.description or ""
            if _is_windows_incoming_bluetooth_port(desc, hwid):
                continue
            if _is_bluetooth_port(desc, hwid):
                self.bluetooth_ports.add(port.device)
                remote = instance_address(hwid)
                peer = format_address(int(remote, 16)) if remote else ""
                if peer:
                    self.port_by_address.setdefault(peer, []).append(port.device)
                name = peers.get(peer, "")
                label = f"{port.device} | Bluetooth | {name} {peer}".rstrip()
            else:
                label = f"{port.device} | {desc or 'Serial'}"
            for box in (self.port, self.second):
                box.addItem(label, port.device)
        selected_port = self.device_port(selected)
        self.port.setCurrentIndex(self.port.findData(selected_port) if selected_port else (0 if self.port.count() == 1 else -1))
        if self.second.count() == 2 and self.port.currentIndex() >= 0:
            self.second.setCurrentIndex(1 - self.port.currentIndex())
        else:
            self.second.setCurrentIndex(-1)
        for box in (self.port, self.second):
            box.setPlaceholderText("Select the board’s COM port")
        self.form.addRow("Local board port", self.port)
        self.form.addRow("Second board port", self.second)
        self.address = QLineEdit()
        self.address.setPlaceholderText("Paste the address from Arm Receiver")
        self.form.addRow("Pairing address", self.address)
        self.interface = QComboBox()
        self.interface.setEditable(True)
        try:
            addresses = sorted({addr for addr in socket.gethostbyname_ex(socket.gethostname())[2]
                                if not addr.startswith("127.")})
            self.interface.addItems(addresses)
        except OSError:
            pass
        self.form.addRow("Receiver LAN IPv4", self.interface)
        self.repeats = QSpinBox()
        self.repeats.setRange(1, 3)
        self.repeats.setValue(1)
        self.form.addRow("Repeats per setting and direction", self.repeats)
        self.share = QLineEdit()
        self.share.setReadOnly(True)
        self.share.setPlaceholderText("Arm Receiver to generate a one-use pairing address")
        layout.addWidget(self.share)
        self.tx_title = QLabel()
        self.tx_detail = QLabel()
        for label in (self.tx_title, self.tx_detail):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            layout.addWidget(label)
            label.hide()
        self.rx_progress = QProgressBar()
        self.rx_progress.setFormat("Received %p%")
        layout.addWidget(self.rx_progress)
        self.rx_progress.hide()
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        layout.addWidget(self.output, 1)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.start = QPushButton()
        self.start.setObjectName("primary")
        self.stop = QPushButton("Cancel test")
        self.stop.setEnabled(False)
        actions.addWidget(self.start)
        actions.addWidget(self.stop)
        self.mode.currentIndexChanged.connect(self.update_mode)
        self.start.clicked.connect(self.begin)
        self.stop.clicked.connect(self.cancel_run)
        self.update_mode()

    def device_port(self, device):
        if not device:
            return None
        if device.transport == "bluetooth":
            matches = self.port_by_address.get(device.address.upper(), [])
            return matches[0] if len(matches) == 1 else None
        return device.address

    def display(self, title, detail, percent):
        self.tx_title.setText(title)
        self.tx_title.setVisible(bool(title))
        self.tx_detail.setText(detail)
        self.tx_detail.setVisible(bool(detail))
        self.rx_progress.setVisible(percent >= 0)
        if percent >= 0:
            self.rx_progress.setValue(percent)

    def update_mode(self):
        mode = self.mode.currentData()
        for widget, visible in ((self.second, mode == "local"), (self.address, mode == "coordinator"),
                                (self.interface, mode == "receiver"), (self.repeats, mode != "receiver")):
            self.form.setRowVisible(widget, visible)
        self.form.setRowVisible(self.suite, mode != "receiver")
        self.share.setVisible(mode == "receiver")
        self.start.setText("Arm Receiver" if mode == "receiver" else "Run Bench Tests")

    def begin(self):
        mode = self.mode.currentData()
        port = self.port.currentData() or ""
        other = ((self.second.currentData() or "") if mode == "local" else
                 self.interface.currentText() if mode == "receiver" else self.address.text()).strip()
        if not port or not other or (mode == "local" and port.casefold() == other.casefold()):
            self.output.appendPlainText("Choose each board’s USB or outgoing Bluetooth port and enter the required address.")
            return
        device = self.controller.selected_device
        snapshot = self.controller.snapshot
        used = {port.casefold(), other.casefold()} if mode == "local" else {port.casefold()}
        active_port = self.device_port(device)
        if active_port and active_port.casefold() in used and snapshot.connection_state not in {
                ConnectionState.DISCONNECTED, ConnectionState.ERROR}:
            if (snapshot.connection_state != ConnectionState.CONNECTED or snapshot.rx_transfer_state in ACTIVE_RX
                    or snapshot.confirmed_radio_state not in (RadioState.STANDBY, RadioState.RX_LISTENING)
                    or snapshot.host_file_transfer or snapshot.test_mode):
                self.output.appendPlainText("Wait for the current board operation to finish, then start the bench.")
                return
            self.reconnect = device
            self.controller.disconnect()
        self.share.clear()
        self.output.clear()
        self.display("Waiting for coordinator" if mode == "receiver" else "Connecting to boards", "", -1)
        self.setup.setEnabled(False)
        self.start.setEnabled(False)
        self.stop.setEnabled(True)
        self.worker = BenchWorker(mode, port, other, self.repeats.value(), self.bluetooth_ports, self)
        self.worker.suite = self.suite.currentData()
        self.worker.message.connect(self.output.appendPlainText)
        self.worker.live_view.connect(self.display)
        self.worker.pairing.connect(self.share.setText)
        self.worker.finished.connect(self.finished_run)
        self.worker.start()

    def cancel_run(self):
        if self.worker:
            self.worker.cancel.set()
            self.stop.setEnabled(False)
            self.output.appendPlainText("Cancelling and restoring radio settings...")

    def reject(self):
        if self.worker:
            self.close_after = True
            self.cancel_run()
        else:
            super().reject()

    def finished_run(self):
        self.worker.deleteLater()
        self.worker = None
        self.setup.setEnabled(True)
        self.start.setEnabled(True)
        self.stop.setEnabled(False)
        self.share.clear()
        if self.reconnect and self.controller.selected_device == self.reconnect:
            self.controller.connect_selected_device()
        self.reconnect = None
        if self.close_after:
            super().reject()
