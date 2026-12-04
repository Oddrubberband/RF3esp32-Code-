"""R30 preset file transfers. All blocking device I/O belongs to the bench worker."""
import csv
from functools import lru_cache
import hashlib
import json
import os
import re
import statistics
import time
import uuid
import zlib
from datetime import datetime, timezone
from pathlib import Path

import serial
from rf3_gui.protocol import console_protocol as cmd

SIZES = (8192, 32768, 131072, 524288, 1000000)
FS_RESERVE = 16_384

@lru_cache(maxsize=len(SIZES))
def sample(size):
    if type(size) is not int or size not in SIZES:
        raise BenchError("Unsupported bench size")
    data = hashlib.shake_256(f"RF3 bench {size} v1".encode()).digest(size)
    return data, f"{zlib.crc32(data):08X}"

RATE_ACK_SETTINGS = ((250, 1), (250, 3), (1000, 1), (1000, 3))
POWER_LEVELS = (0, 1, 2, 3)
PRESETS = tuple((rate, group, power) for power in POWER_LEVELS for rate, group in RATE_ACK_SETTINGS)
WINDOW_SETTINGS = tuple((1000, group, 2) for group in (3, 6, 12, 24, 0))
ALL_PRESETS = set(PRESETS) | set(WINDOW_SETTINGS)
SELECTIVE_BUILDS = {f"RF3-R{rev}-{board}" for rev in (39, 41) for board in ("CUSTOM", "EBYTE")}
ACK_GROUPS = (0, 1, 3, 6, 12, 24)

def group_label(group):
    return "Adaptive 1–24" if group == 0 else f"Fixed ×{group}"

CUSTOM_BUILDS = {"RF3-R41-CUSTOM", "RF3-R39-CUSTOM", "RF3-R30-CUSTOM", "RF3-R33-CUSTOM", "RF3-R34-CUSTOM", "RF3-R35-CUSTOM", "RF3-R36-CUSTOM"}
EBYTE_BUILD = "RF3-R30-EBYTE"
EBYTE_BUILDS = {EBYTE_BUILD, "RF3-R39-EBYTE", "RF3-R41-EBYTE"}
BUILDS = CUSTOM_BUILDS | EBYTE_BUILDS
ACTIVE_RX = {"Receiving", "WaitingForEnd", "Verifying", "Publishing"}
IDLE_TX = {"Idle", "Completed", "Failed", "Cancelled", "SentUnconfirmed"}
FIELDS = ("utc", "sender", "receiver", "air_kbps", "ack_group", "power_level", "repeat", "result",
          "transfer_id", "file_bytes", "crc32", "seconds", "Bps", "retries", "tx_state", "rx_state", "rx_id", "rx_bytes", "rx_crc32", "detail", "ack_mode", "source_kind", "tx_window_peak", "tx_window_last", "tx_repair_frames")


class BenchError(RuntimeError):
    pass


class Cancelled(BenchError):
    pass


def check_cancel(event):
    if event.is_set():
        raise Cancelled("Bench cancelled")


class Board:
    def __init__(self, port, bluetooth=False, cancel=None):
        self.cancel = cancel
        self.bluetooth = bluetooth
        self.io = serial.Serial(port=None, baudrate=115200, timeout=.2, write_timeout=8 if bluetooth else 2)
        self.io.dtr = self.io.rts = False
        self.io.port = port
        self.io.open()
        self.original = None
        self.changed = False
        self.active = False
        self.uploading = self.downloading = False
        self.build = ""
        self.buffer = bytearray()
        self.size = 0
        self.source_name = ""
        self.owned = set()
        self.before_pair = set()
        self.prior_rx_id = None
        self.expected_rx_id = None

    def ask(self, command, match, timeout=6):
        self.io.write((command+"\r\n").encode("ascii"))
        end = time.monotonic()+timeout
        while time.monotonic() < end:
            part = self.io.read_until(b"\n", 8192)
            self.buffer.extend(part)
            if len(self.buffer)>16384:
                self.buffer.clear()
                raise BenchError("Oversized board response")
            if not part.endswith(b"\n"):
                continue
            line=self.buffer.decode("utf-8","replace").strip()
            self.buffer.clear()
            if line.startswith(("ERR ", "UPLOAD ERROR ", "DOWNLOAD ERROR ", "UPLOAD CANCEL ERROR", "DOWNLOAD CANCEL ERROR")):
                raise BenchError(line)
            value=match(line)
            if value is not None:
                return value
        raise BenchError(f"Board timed out on {command.split()[0]}")

    def line(self, command, expected, timeout=6):
        return self.ask(command, lambda line: line if line == expected else None, timeout)

    def object(self, command, key):
        # On SPP, earlier commands and notifications can leave an unsolicited status
        # in the queue. Only accept a STATUS snapshot after this request's OK.
        acknowledged = not (self.bluetooth and command == "STATUS")
        def match(line):
            nonlocal acknowledged
            if not acknowledged:
                acknowledged = line == "OK STATUS"
                return None
            if line.startswith("{"):
                try:
                    value=json.loads(line)
                except ValueError:
                    return None
                if isinstance(value,dict) and key in value:
                    return value
            return None
        return self.ask(command,match)

    def status(self):
        return self.object("STATUS","tx_state")

    def radio_command(self, command, usb_match, timeout=12):
        if self.bluetooth:
            self.line(command, "OK " + command, timeout)
        else:
            self.ask(command, lambda line: line if usb_match(line) else None, timeout)

    def standby(self):
        self.radio_command("STANDBY", lambda line: line.startswith("Radio is in standby on channel "))

    def stop(self):
        if self.active:
            self.radio_command("STOP", lambda line: line in {
                "Radio is already in standby.", "Stop complete. Radio is in standby."}, 14)
            if self.status().get("state") != "Standby":
                raise BenchError("STOP did not return the board to standby")
            self.active=False

    def identify(self):
        hello=self.object("HELLO","rf3_protocol")
        self.build=hello.get("build","")
        if self.build not in BUILDS:
            raise BenchError(f"Preset tests require R30 or a supported later custom/EBYTE build. This board reports {self.build or 'unknown'}.")
        if not self.bluetooth and hello.get("usb_host_sync") is not True:
            raise BenchError("USB synchronization unavailable. Select the board's outgoing Bluetooth port for a wireless run.")
        s=self.status()
        if (s.get("state") not in {"Standby","RxListening"} or s.get("loop")!="None" or
            s.get("rx_state") in ACTIVE_RX or s.get("tx_state") not in IDLE_TX or
            s.get("test_mode") is not False or s.get("host_stored_tx") is not True or
            s.get("file_guard") is not True or s.get("battery_cutoff") is True or s.get("nrf_rail") is False):
            raise BenchError(f"{self.build} is busy or unavailable. Finish its current operation first.")
        if (s.get("rx_state") == "Failed" and str(s.get("rx_error", "")).lower() == "timeout"
                and tx_id(s.get("rx_id"))):
            raise BenchError(f"{self.build} has a timed-out receive that can resume. Resolve it before bench testing.")
        self.original=dict(s)
        return self.build

    def file_identity(self, name):
        self.downloading = True
        try:
            ready = self.ask(cmd.download_begin_hex_command(name),
                             lambda line: line.split() if line.startswith("DOWNLOAD READYHEX ") else None,
                             timeout=30)
        except BenchError as exc:
            if str(exc).startswith(("DOWNLOAD ERROR", "ERR ")):
                self.downloading = False
            if str(exc) == "DOWNLOAD ERROR file_not_found_or_too_large":
                return None
            raise
        self.line("DOWNLOAD CANCEL", "DOWNLOAD CANCELLED")
        self.downloading = False
        if (len(ready) != 5 or ready[2].lower() != name.encode().hex()
                or not ready[3].isdigit() or not re.fullmatch(r"[0-9a-fA-F]{8}", ready[4])):
            raise BenchError(f"{self.build}: invalid identity reply for {name}")
        return int(ready[3]), ready[4].upper()

    def storage_page(self, offset):
        page = self.object(cmd.storage_list_command(offset), "storage")["storage"]
        if (page.get("op") != "list" or page.get("offset") != offset
                or not isinstance(page.get("files"), list)
                or type(page.get("capacity")) is not int or type(page.get("used")) is not int
                or not 0 <= page["used"] <= page["capacity"]):
            raise BenchError(f"{self.build}: storage listing failed ({page.get('message', 'invalid page')})")
        return page

    def inventory(self):
        names = set()
        offset = 0
        while True:
            page = self.storage_page(offset)
            names.update(entry["name"] for entry in page["files"])
            following = page["next"]
            if following is None:
                return names
            if type(following) is not int or following <= offset:
                raise BenchError("Invalid storage pagination")
            offset = following

    def begin_pair(self, size):
        sample(size)
        if self.size or not self.changed:
            raise BenchError("Previous file pair has not been cleaned up")
        self.before_pair = self.inventory()
        self.size = size
        self.owned.clear()
        self.source_name = ""
        self.prior_rx_id = None
        self.expected_rx_id = None

    def remove_owned(self, name):
        if name not in self.owned or name in self.before_pair:
            raise BenchError("Unexpected bench cleanup target")
        identity = self.file_identity(name)
        if identity is None and name not in self.inventory():
            self.owned.remove(name)
            return
        if identity != (self.size, sample(self.size)[1]):
            raise BenchError(f"{self.build}: identity changed for {name}; inspect it before cleanup")
        reply = self.object(cmd.storage_delete_command(name), "storage")["storage"]
        if reply.get("op") != "delete" or reply.get("name") != name or name in self.inventory():
            raise BenchError(f"{self.build}: deletion of {name} was not confirmed")
        self.owned.remove(name)

    def receive_space(self):
        required = self.size + self.size // 4 + FS_RESERVE
        def free_bytes():
            page = self.storage_page(0)
            return page["capacity"] - page["used"]
        free = free_bytes()
        if free < required and self.source_name in self.owned:
            # The outbound copy is already on the peer. Release it before return RX.
            self.remove_owned(self.source_name)
            self.source_name = ""
            free = free_bytes()
        if free < required:
            raise BenchError(f"{self.build}: {free:,} bytes free; {required:,} needed for {self.size:,} bytes")
        return f"{self.build}: {free:,} bytes free for {self.size:,}-byte file"

    def expect_receive(self, tid):
        if not self.size or self.prior_rx_id is None or not tx_id(tid) or tid == self.prior_rx_id:
            raise BenchError("Invalid receive attempt identity")
        self.expected_rx_id = tid

    def capture_receive(self):
        if self.prior_rx_id is None:
            return
        state = self.status()
        tid = tx_id(state.get("rx_id"))
        if not tid or tid == self.prior_rx_id or state.get("rx_state") != "Completed":
            return
        if tid != self.expected_rx_id:
            raise BenchError(f"{self.build}: received file {state.get('rx_last') or tid} has no matching bench sender; retained")
        name = state.get("rx_last") or ""
        if (state.get("rx_bytes") != f"{self.size}/{self.size}" or
                state.get("rx_crc32") != sample(self.size)[1] or
                not re.fullmatch(rf"rx_{tid}(?:_[0-9]{{3}})?[.]bin", name) or name in self.before_pair):
            raise BenchError(f"{self.build}: cannot identify the received bench copy for {tid}")
        self.owned.add(name)
        self.source_name = name
        self.prior_rx_id = None
        self.expected_rx_id = None

    def clean_pair(self):
        if not self.size:
            return
        self.capture_receive()
        for name in sorted(self.owned):
            self.remove_owned(name)
        self.size = 0
        self.source_name = ""
        self.prior_rx_id = None
        self.expected_rx_id = None

    def prepare(self, repeats):
        if self.original is None or self.changed:
            raise BenchError("Invalid bench preparation")
        if repeats not in (1,2,3):
            raise BenchError("Invalid repeat count")
        self.identify()  # Refresh the idle-state check just before taking control.
        self.changed=True
        self.standby()
        s=self.status()
        if s.get("state")!="Standby" or s.get("air_rate_kbps") not in (250,1000,2000) or s.get("ack_group") not in ACK_GROUPS:
            raise BenchError("Could not read starting radio settings")
        for k in ("air_rate_kbps","ack_group","channel","power"):
            self.original[k]=s[k]
        return f"{self.build} ready"

    def stage(self, on_upload=None):
        if not self.size:
            raise BenchError("No active file pair")
        data, crc = sample(self.size)
        self.capture_receive()
        if self.source_name and self.source_name in self.owned:
            if self.file_identity(self.source_name) != (self.size, crc):
                raise BenchError("Return file identity changed")
            return self.source_name
        self.receive_space()
        name = "bench_" + uuid.uuid4().hex[:12] + ".bin"
        if name in self.before_pair or self.file_identity(name) is not None:
            raise BenchError("Bench source name collision")
        self.uploading = True
        try:
            try:
                self.line(cmd.upload_begin_command(name,self.size,int(crc,16),256,create_only=True),
                          f"UPLOAD READY {name} {self.size} {crc} 256")
            except BenchError as exc:
                if str(exc).startswith(("UPLOAD ERROR", "ERR ")):
                    self.uploading = False
                raise
            next_update = 0
            for seq,pos in enumerate(range(0,self.size,256)):
                if self.cancel is not None:
                    check_cancel(self.cancel)
                chunk=data[pos:pos+256]
                self.line(cmd.upload_data_command(seq,chunk),f"UPLOAD ACK {seq} {pos+len(chunk)}")
                if on_upload:
                    now = time.monotonic()
                    written = pos + len(chunk)
                    if now >= next_update or written == self.size:
                        on_upload(written)
                        next_update = now + 1
            replies={f"UPLOAD {tag} {name} {self.size} {crc}" for tag in ("COMPLETE","STORED")}
            # An END reply can be lost after SPIFFS publishes the source.
            self.owned.add(name)
            self.source_name = name
            self.ask("UPLOAD END",lambda x:x if x in replies else None, timeout=60)
            self.uploading = False
        finally:
            if self.uploading:
                self.line("UPLOAD CANCEL","UPLOAD CANCELLED")
                self.uploading=False

        return name

    def channel(self, number):
        self.radio_command(f"CHANNEL {number}", lambda line: line == f"Radio reinitialized on channel {number}")

    def settings(self, rate, group):
        self.line(f"RATE {rate}",f"OK RATE {rate}")
        self.line(f"ACKGROUP {group}",f"OK ACKGROUP {group}")
        s=self.status()
        if (s.get("state"),s.get("air_rate_kbps"),s.get("ack_group"))!=("Standby",rate,group):
            raise BenchError("Rate or ACK group readback mismatch")
        return s

    def configure(self, rate, group, power):
        if (rate,group,power) not in ALL_PRESETS:
            raise BenchError("Unsupported preset")
        self.standby()
        if self.status()["channel"]!=0:
            self.channel(0)
        s=self.settings(rate,group)
        if s.get("channel")!=0:
            raise BenchError("Channel 0 readback failed")
        self.power(power,s)

    def power(self, level, s):
        if s.get("power")!=level:
            self.radio_command(f"POWER {level}", lambda line: line.startswith(f"Packet TX power set to {level} "))
            if self.status().get("power")!=level:
                raise BenchError("Power readback failed")

    def receive(self):
        self.prior_rx_id = self.status()["rx_id"]
        self.active=True
        self.radio_command("RX", lambda line: line == "RX listening on channel 0")
        s=self.status()
        if s.get("state")!="RxListening" or s.get("rx_no_ack") is not False:
            raise BenchError("Receiver did not confirm Reliable RX")

    def send(self):
        self.active=True
        command=cmd.stored_tx_command(self.source_name,identity=(self.size,int(sample(self.size)[1],16)))
        self.line(command,"OK "+command, timeout=90)

    def restore(self):
        if not self.changed:
            return
        if self.downloading:
            self.line("DOWNLOAD CANCEL", "DOWNLOAD CANCELLED")
            self.downloading = False
        if self.uploading:
            self.line("UPLOAD CANCEL", "UPLOAD CANCELLED")
            self.uploading = False
        self.stop()
        self.standby()
        self.clean_pair()
        orig=self.original
        if orig.get("air_rate_kbps") in (250,1000,2000) and orig.get("ack_group") in ACK_GROUPS:
            if self.status()["channel"]!=orig["channel"]:
                self.channel(orig["channel"])
            s=self.settings(orig["air_rate_kbps"],orig["ack_group"])
            self.power(orig["power"],s)
            if orig.get("selected") and orig["selected"]!=s.get("selected"):
                command=cmd.select_stored_command(orig["selected"])
                self.line(command,"OK "+command)
        if orig["state"]=="RxListening" or orig.get("rx_no_ack") != self.status().get("rx_no_ack"):
            mode="RXNOACK" if orig.get("rx_no_ack") else "RX"
            self.radio_command(mode, lambda line: line == f"RX listening on channel {orig['channel']}")
            if orig["state"]=="Standby":
                self.standby()
        last=self.status()
        if (any(last.get(k) != orig.get(k) for k in ("state", "channel", "rx_no_ack", "power", "ack_group"))
                or (orig.get("selected") and last.get("selected") != orig["selected"])):
            raise BenchError("Original state could not be verified")
        self.changed=False

    def close(self):
        self.io.close()


def tx_id(value):
    return value if isinstance(value,str) and re.fullmatch("[0-9A-Fa-f]{8}",value) and int(value,16) else ""


def confirmed(tx,rx,prior_tx,prior_rx,size,crc,source_name):
    tid=tx_id(tx.get("tx_id"))
    if not tid or tid in (prior_tx,prior_rx) or rx.get("rx_id")!=tid:
        return False
    packets=(size+19)//20
    return (tx.get("tx_state")==rx.get("rx_state")=="Completed" and tx.get("peer_complete") is True and
            tx.get("tx_no_ack") is False and rx.get("rx_no_ack") is False and tx.get("tx_file")==source_name and
            tx.get("tx_bytes")==rx.get("rx_bytes")==f"{size}/{size}" and rx.get("rx_seq")==f"{packets}/{packets}" and
            tx.get("tx_crc32")==rx.get("rx_crc32")==crc and
            str(rx.get("rx_error","")).lower()=="none" and str(tx.get("tx_error","")).lower()=="none")


def reported_bytes(status, key, size):
    match = re.fullmatch(rf"(\d{{1,10}})/{size}", str(status.get(key)))
    if match and int(match[1]) <= size:
        return int(match[1])
    return None


def transfer_view(tx, rx, size, elapsed, quiet):
    sent = reported_bytes(tx, "tx_bytes", size)
    received = reported_bytes(rx, "rx_bytes", size)
    def endpoint(label, state, count):
        amount = f"{count:,}/{size:,} B" if count is not None else "awaiting byte count"
        return f"{label} {state or 'awaiting report'} · {amount}"

    lines = [endpoint("TX", tx.get("tx_state"), sent), endpoint("RX", rx.get("rx_state"), received)]
    if tx.get("tx_id"):
        lines[0] += f" · ID {tx['tx_id']}"
    timing = [f"{elapsed:.0f} s elapsed"]
    if received and elapsed > 0:
        rate = received / elapsed
        timing.append(f"RX average {rate / 1024:.2f} KiB/s")
        if received < size and quiet < 10:
            timing.append(f"estimated {((size - received) / rate):.0f} s left")
    if received == size:
        timing.append("awaiting delivery and CRC confirmation")
    if quiet >= 10:
        timing.append(f"{quiet:.0f} s without byte progress (150 s timeout)")
    lines.append(" · ".join(timing))
    metrics = [f"{label} {tx[key]}" for key, label in (
        ("tx_retries", "Retries"), ("tx_window_last", "Last ACK window"),
        ("tx_window_peak", "Peak window"), ("tx_repair_frames", "Repair frames"))
        if tx.get(key) is not None]
    if metrics:
        lines.append(" · ".join(metrics))
    return "\n".join(lines), (received * 100 // size if received is not None else -1)


def run_matrix(a,b,repeats,stop,log,report_dir=None, suite="power", on_view=None):
    if suite == "quick":
        presets, sizes = ((250, 1, 0),), (131072, 1000000)
    elif suite == "power":
        presets, sizes = PRESETS, SIZES
    elif suite == "windows":
        presets, sizes = WINDOW_SETTINGS, SIZES
    else:
        raise BenchError("Unknown bench suite")
    report_dir=Path(report_dir or os.environ.get("RF3_LOG_DIR") or Path(os.environ.get("LOCALAPPDATA",Path.home()))/"RF3"/"logs")
    report_dir.mkdir(parents=True,exist_ok=True)
    path=report_dir/("RF3-Bench-"+time.strftime("%Y%m%d-%H%M%S")+"-"+uuid.uuid4().hex[:6]+".csv")
    log("Results: "+str(path))
    with path.open("x",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=FIELDS)
        writer.writeheader(); f.flush()
        names=[dev.identify() for dev in (a,b)]
        if not EBYTE_BUILDS.intersection(names) or not CUSTOM_BUILDS.intersection(names):
            raise BenchError("Select one supported custom board and one EBYTE board")
        if suite == "windows" and not set(names).issubset(SELECTIVE_BUILDS):
            raise BenchError("The ACK window comparison requires R39 or R41 firmware on both boards.")
        results=[]
        total = repeats * len(presets) * len(sizes) * 2
        title = "Preparing boards"

        def show(detail, percent=-1):
            if on_view:
                on_view(title, detail, percent)

        show("Reading starting radio settings")
        for dev in (a,b):
            check_cancel(stop)
            log(dev.prepare(repeats))
        for rep in range(1,repeats+1):
            for rate,group,power in (presets if rep%2 else reversed(presets)):
                for size in sizes:
                    _, crc = sample(size)
                    try:
                        title = f"Preparing round trip · {size:,} bytes"
                        show("Checking the file inventory on both boards")
                        for dev in (a,b):
                            dev.begin_pair(size)
                        for tx,rx,src,dst in ((a,b,*names),(b,a,*reversed(names))):
                            check_cancel(stop)
                            row=dict(file_bytes=size,crc32=crc,utc=datetime.now(timezone.utc).isoformat(),sender=src,receiver=dst,air_kbps=rate,ack_group=group,ack_mode=group_label(group),power_level=power,repeat=rep,result="Failed")
                            title = (f"TX {len(results)+1}/{total} · {src} → {dst} · {size:,} bytes\n"
                                     f"{rate} kbps · {group_label(group)} · power {power} · repeat {rep}/{repeats}")
                            log(title.replace("\n", " · "))
                            try:
                                show("Checking receiver storage")
                                log(rx.receive_space())
                                show("Preparing the sender’s file (upload or verified return copy)")
                                def upload_progress(written):
                                    show(f"Uploading to sender storage · {written:,}/{size:,} bytes ({100*written//size}%)")

                                source_name = tx.stage(on_upload=upload_progress) if on_view else tx.stage()
                                row["source_kind"] = "received_copy" if source_name.startswith("rx_") else "staged"
                                show(f"Configuring both radios for {source_name}")
                                for dev in (tx,rx):
                                    dev.configure(rate,group,power)
                                pre_tx=tx.status()["tx_id"];pre_rx=rx.status()["rx_id"]
                                show(f"Arming reliable receive for {source_name}")
                                rx.receive()
                                check_cancel(stop)
                                start=time.perf_counter()
                                last_progress = start
                                best_bytes = 0
                                bound_id = None
                                last_display = -1
                                show(f"Starting radio TX of {source_name}")
                                tx.send()
                                while True:
                                    check_cancel(stop)
                                    t=tx.status(); r=rx.status()
                                    elapsed=time.perf_counter()-start
                                    row.update(tx_state=t.get("tx_state"), rx_state=r.get("rx_state"),
                                               rx_id=r.get("rx_id"), rx_bytes=r.get("rx_bytes"), rx_crc32=r.get("rx_crc32"))
                                    fresh=tx_id(t.get("tx_id"))
                                    if fresh and fresh!=pre_tx:
                                        if fresh != bound_id and fresh != pre_rx:
                                            rx.expect_receive(fresh)
                                            bound_id = fresh
                                        row.update(transfer_id=fresh,retries=t.get("tx_retries",""))
                                        for key in ("tx_window_peak", "tx_window_last", "tx_repair_frames"):
                                            row[key] = t.get(key, "")
                                        if t["tx_state"] in ("Failed","Cancelled") or (r["rx_id"]==fresh and r["rx_state"] in ("Failed","Cancelled")):
                                            raise BenchError(f"TX {t['tx_state']} ({t.get('tx_error')}); RX {r['rx_state']} ({r.get('rx_error')})")
                                    if confirmed(t,r,pre_tx,pre_rx,size,crc,source_name):
                                        row.update(result="Verified",file_bytes=size,crc32=crc,seconds=round(elapsed,3),Bps=round(size/elapsed,1))
                                        break
                                    current_tx = t if bound_id and fresh == bound_id else {}
                                    current_rx = r if current_tx and r.get("rx_id") == bound_id else {}
                                    for endpoint, key in ((current_tx, "tx_bytes"), (current_rx, "rx_bytes")):
                                        count = reported_bytes(endpoint, key, size)
                                        if count is not None and best_bytes < count:
                                            best_bytes = count
                                            last_progress = start + elapsed
                                    if on_view and elapsed - last_display >= 1:
                                        show(*transfer_view(current_tx, current_rx, size, elapsed, start + elapsed - last_progress))
                                        last_display = elapsed
                                    if start + elapsed - last_progress >= 150:
                                        raise BenchError("150 s without transfer progress or receiver confirmation")
                                    stop.wait(.25)
                            except Cancelled as exc:
                                row.update(result="Cancelled",detail=str(exc))
                                raise
                            except BenchError as exc:
                                row["detail"]=str(exc)
                            except Exception as exc:
                                row["detail"] = str(exc)
                                raise
                            finally:
                                writer.writerow(row); f.flush();results.append(row)
                                verified = row["result"] == "Verified"
                                detail = (f"{row['seconds']} s · {row['Bps']} B/s · {row['retries']} retries · CRC32 {crc}"
                                          if verified else row.get("detail", ""))
                                if row.get("tx_window_peak") not in (None, ""):
                                    detail += f" · peak ACK window {row['tx_window_peak']}"
                                if row.get("tx_repair_frames") not in (None, ""):
                                    detail += f" · repair frames {row['tx_repair_frames']}"
                                result = f"TX {len(results)}/{total} {row['result']} · {detail}"
                                log(result)
                                show(result, 100 if verified else -1)
                                failures = []
                                for dev in (tx, rx):
                                    try:
                                        dev.stop()
                                    except Exception as exc:
                                        failures.append(str(exc))
                                if failures:
                                    raise BenchError("Stopped suite during cleanup: " + ", ".join(failures))
                    finally:
                        cleanup_errors = []
                        show("Cleaning up the round-trip files and checking both board listings")
                        for dev in (a,b):
                            try:
                                dev.clean_pair()
                            except Exception as exc:
                                cleanup_errors.append(str(exc))
                        if cleanup_errors:
                            raise BenchError("Pair cleanup incomplete: " + ", ".join(cleanup_errors))
                        log(f"Pair cleanup confirmed for {size:,} bytes on both boards.")
        for src in names:
            for power in dict.fromkeys(p[2] for p in presets):
                settings = [(r,g) for r,g,p in presets if p == power]
                for size in sizes:
                    medians = {}
                    for rate, group in settings:
                        speeds = [row["Bps"] for row in results
                                  if row["file_bytes"] == size and row["sender"] == src and row["power_level"] == power
                                  and row["air_kbps"] == rate and row["ack_group"] == group
                                  and row["result"] == "Verified"]
                        if speeds:
                            medians[rate, group] = statistics.median(speeds), len(speeds)
                    baseline_key = (1000,3) if suite == "windows" else (250,1)
                    baseline = medians.get(baseline_key)
                    for rate, group in settings:
                        label = f"{src}, {size:,} bytes, power {power}: {rate} kbps {group_label(group)}"
                        if (rate, group) not in medians:
                            log(f"{label} - 0/{repeats} verified")
                            continue
                        speed, count = medians[rate, group]
                        gain = f" ({100 * (speed / baseline[0] - 1):+.1f}% vs {baseline_key[0]}/{baseline_key[1]})" if baseline and len(settings) > 1 else ""
                        log(f"{label} - {count}/{repeats} verified, median {speed:.1f} B/s{gain}")
    return path
