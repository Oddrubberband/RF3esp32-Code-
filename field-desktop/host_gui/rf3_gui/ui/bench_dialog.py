"""Operator controls for the R30 USB preset bench."""
import socket
import threading

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)
from serial.tools.list_ports import comports

from rf3_gui.app.bench import ACTIVE_RX, Board, BenchError, run_matrix
from rf3_gui.app.bench_link import Peer, arm
from rf3_gui.app.state_model import ConnectionState, RadioState


class BenchWorker(QThread):
    message = Signal(str)
    pairing = Signal(str)

    def __init__(self, mode, port, other, repeats, parent):
        super().__init__(parent)
        self.mode = mode
        self.port = port
        self.other = other
        self.repeats = repeats
        self.cancel = threading.Event()

    def run(self):
        devices = []
        try:
            local = Board(self.port)
            devices.append((self.port, local))
            if self.mode == "receiver":
                local.identify()
                arm(local, self.other, self.cancel, self.pairing.emit, self.message.emit)
            else:
                second = Board(self.other) if self.mode == "local" else Peer(self.other, self.cancel)
                devices.append(("Other board", second))
                run_matrix(local, second, self.repeats, self.cancel, self.message.emit)
            self.message.emit("Session finished.")
        except Exception as exc:
            self.message.emit(f"Session stopped: {exc}")
        finally:
            for label, device in reversed(devices):
                try:
                    device.restore()
                except Exception as exc:
                    self.message.emit(f"{label}: could not confirm restoration ({exc}). Check this board.")
                finally:
                    try:
                        device.close()
                    except OSError as exc:
                        self.message.emit(f"{label}: {exc}")


class BenchDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.controller = window._controller
        self.worker = None
        self.reconnect = None
        self.close_after = False
        self.setWindowTitle("Preset transfer bench")
        self.resize(650, 505)
        layout = QVBoxLayout(self)
        help_text = QLabel("One R30 custom board and one R30 EBYTE board alternate sending an 8 KiB file on channel 0. Each board keeps the received copies. Speed includes the time to observe completion over USB.")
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
        ports = sorted({port.device for port in comports()})
        self.port, self.second = QComboBox(), QComboBox()
        for box in (self.port, self.second):
            box.setEditable(True)
            box.addItems(ports)
        selected = self.controller.selected_device
        if selected and selected.address in ports:
            self.port.setCurrentText(selected.address)
        self.second.setCurrentText(next((port for port in ports if port != self.port.currentText()), ""))
        self.form.addRow("Local USB port", self.port)
        self.form.addRow("Second USB port", self.second)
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
        self.repeats.setValue(2)
        self.form.addRow("Repeats per setting and direction", self.repeats)
        self.share = QLineEdit()
        self.share.setReadOnly(True)
        self.share.setPlaceholderText("Arm Receiver to generate a one-use pairing address")
        layout.addWidget(self.share)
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

    def update_mode(self):
        mode = self.mode.currentData()
        for widget, visible in ((self.second, mode == "local"), (self.address, mode == "coordinator"),
                                (self.interface, mode == "receiver"), (self.repeats, mode != "receiver")):
            self.form.setRowVisible(widget, visible)
        self.share.setVisible(mode == "receiver")
        self.start.setText("Arm Receiver" if mode == "receiver" else "Run Bench Tests")

    def begin(self):
        mode = self.mode.currentData()
        port = self.port.currentText().strip()
        other = (self.second.currentText() if mode == "local" else
                 self.interface.currentText() if mode == "receiver" else self.address.text()).strip()
        if not port or not other or (mode == "local" and port.casefold() == other.casefold()):
            self.output.appendPlainText("Enter the required addresses and select distinct USB ports.")
            return
        device = self.controller.selected_device
        snapshot = self.controller.snapshot
        used = {port.casefold(), other.casefold()} if mode == "local" else {port.casefold()}
        if device and device.address.casefold() in used and snapshot.connection_state not in {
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
        self.setup.setEnabled(False)
        self.start.setEnabled(False)
        self.stop.setEnabled(True)
        self.worker = BenchWorker(mode, port, other, self.repeats.value(), self)
        self.worker.message.connect(self.output.appendPlainText)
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
