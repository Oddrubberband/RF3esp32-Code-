from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


PROTOCOL_V2_MAX_FILE_SIZE = 1_310_720
CONSOLE_COMMAND_MAX_CHARS = 159
REMOTE_COMMAND_MAX_BYTES = 26
TEXT_MESSAGE_MAX_BYTES = 154
BATTERY_CUTOFF_MV = 20_400
BATTERY_RESET_MV = 21_000
DEFAULT_CHANNEL = 76
MIN_CHANNEL = 0
MAX_CHANNEL = 125
MIN_POWER_LEVEL = 0
MAX_POWER_LEVEL = 3


class ConnectionState(str, Enum):
    DISCONNECTED = "Disconnected"
    SEARCHING = "Searching"
    CONNECTING = "Connecting"
    CONNECTED = "Connected"
    BUSY = "Busy"
    ERROR = "Error"


class RadioState(str, Enum):
    BOOT = "Boot"
    STANDBY = "Standby"
    RX_LISTENING = "RxListening"
    TX_BUSY = "TxBusy"
    SLEEP = "Sleep"
    POWER_DOWN = "PowerDown"
    CW_TEST = "CwTest"
    FAULT = "Fault"
    UNKNOWN = "Unknown"


class TransferState(str, Enum):
    IDLE = "Idle"
    PREPARING = "Preparing"
    HANDSHAKING = "Handshaking"
    TRANSFERRING = "Transferring"
    VERIFYING = "Verifying"
    COMPLETED = "Completed"
    SENT_UNCONFIRMED = "Sent (unconfirmed)"
    CANCELLING = "Cancelling"
    CANCELLED = "Cancelled"
    FAILED = "Failed"


@dataclass(frozen=True)
class DeviceInfo:
    name: str
    address: str
    transport: str
    firmware_version: str = "unknown"
    protocol_version: str = "unknown"
    bluetooth_address: str = ""
    paired: bool = False
    seen_in_scan: bool = False


@dataclass(frozen=True)
class RadioCapabilities:
    supports_no_ack_files: bool = False
    supports_test_mode: bool = False
    supports_stored_file_tx: bool = False
    supports_file_guard: bool = False
    supports_create_upload: bool = False
    host_chunk_max: int = 64
    supports_host_storage: bool = False
    min_channel: int = MIN_CHANNEL
    max_channel: int = MAX_CHANNEL
    power_levels: tuple[int, ...] = (0, 1, 2, 3)
    operating_modes: tuple[str, ...] = (
        "Standby",
        "RxListening",
        "Sleep",
        "PowerDown",
    )
    modulation_modes: tuple[str, ...] = ("nRF24 packet mode (fixed)",)
    supports_cw_test: bool = True
    supports_battery_percent: bool = False
    supports_board_power: bool = False
    supports_host_file_upload: bool = False
    supports_host_file_download: bool = False
    supports_host_chunk_retry: bool = False
    supports_remote_commands: bool = False
    supports_text_messages: bool = False
    supports_host_echo: bool = False


@dataclass(frozen=True)
class Telemetry:
    battery_percent: int | None = None
    sense_mv: int | None = None
    sense_raw: int | None = None
    sense_calibrated: bool = False
    sense_saturated: bool = False
    sense_noisy: bool = False
    battery_mv: int | None = None
    battery_estimated_mv: int | None = None
    battery_remaining_mah: int | None = None
    battery_age_ms: int | None = None
    battery_latch_enabled: bool = False
    battery_windows: int | None = None
    battery_interval_mv: int | None = None
    battery_state: str = ""
    gpio15_latched: bool = False
    battery_cutoff: bool = False
    battery_shutdown_pending: bool = False
    battery_persisted: bool = False
    power_good: bool | None = None
    nrf_rail: bool | None = None
    last_fault: int = 0
    last_tx_ok: bool = False
    tx_timeout: bool = False
    rx_packets: int = 0
    rx_saved: int = 0
    rx_saved_bytes: int = 0
    last_rx_file: str = ""
    last_rx_path: str = ""
    rpd: bool = False


@dataclass(frozen=True)
class DeviceSnapshot:
    rx_no_ack: bool = False
    rx_transfer_state: str = ""
    rx_transfer_id: str = ""
    rx_attempt: int = 0
    host_file_transfer: bool = False
    rx_received_bytes: int = 0
    rx_total_bytes: int = 0
    rx_error: str = ""
    profile: str = ""
    active_tx_file: str = ""
    connection_state: ConnectionState = ConnectionState.DISCONNECTED
    connection_detail: str = ""
    test_mode: bool = False
    test_tx_count: int = 0
    test_tx_bytes: int = 0
    requested_radio_state: RadioState = RadioState.UNKNOWN
    confirmed_radio_state: RadioState = RadioState.UNKNOWN
    air_rate_kbps: int | None = None
    ack_group: int | None = None
    channel: int = DEFAULT_CHANNEL
    power_level: int | None = None
    selected_file: str = ""
    telemetry: Telemetry = field(default_factory=Telemetry)
    capabilities: RadioCapabilities = field(default_factory=RadioCapabilities)
    fem_antenna: int | None = None
    fem_lna: str | None = None


@dataclass(frozen=True)
class StoredFile:
    name: str
    size: int


@dataclass(frozen=True)
class StorageListing:
    files: tuple[StoredFile, ...] = ()
    used: int = 0
    capacity: int = 0
    available: bool = False


@dataclass(frozen=True)
class TransferProgress:
    state: TransferState
    sent_bytes: int = 0
    total_bytes: int = 0
    message: str = ""
    source_path: Path | None = None

    @property
    def ratio(self) -> float:
        if self.total_bytes <= 0:
            return 0.0 if self.state not in {TransferState.COMPLETED, TransferState.SENT_UNCONFIRMED} else 1.0
        return max(0.0, min(1.0, self.sent_bytes / self.total_bytes))
