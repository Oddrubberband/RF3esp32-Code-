"""R30 preset file transfers. All blocking device I/O belongs to the bench worker."""
import csv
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

PAYLOAD = hashlib.shake_256(b"RF3 R31 repeatable 8 KiB bench v1").digest(8192)
NAME = "rf3_bench_8k.bin"
SIZE = len(PAYLOAD)
CRC = zlib.crc32(PAYLOAD)
CRC_TEXT = f"{CRC:08X}"
PRESETS = ((250, 1), (250, 3), (1000, 1), (1000, 3))
BUILDS = {"RF3-R30-CUSTOM", "RF3-R30-EBYTE"}
ACTIVE_RX = {"Receiving", "WaitingForEnd", "Verifying", "Publishing"}
IDLE_TX = {"Idle", "Completed", "Failed", "Cancelled", "SentUnconfirmed"}
FIELDS = ("utc", "sender", "receiver", "air_kbps", "ack_group", "repeat", "result",
          "transfer_id", "file_bytes", "crc32", "seconds", "Bps", "retries", "tx_state", "rx_state", "rx_id", "rx_bytes", "rx_crc32", "detail")


class BenchError(RuntimeError):
    pass


class Cancelled(BenchError):
    pass


def check_cancel(event):
    if event.is_set():
        raise Cancelled("Bench cancelled")


class Board:
    def __init__(self, port):
        self.io = serial.Serial(port=None, baudrate=115200, timeout=.2, write_timeout=2)
        self.io.dtr = self.io.rts = False
        self.io.port = port
        self.io.open()
        self.original = None
        self.changed = False
        self.active = False
        self.uploading = self.downloading = False
        self.build = ""
        self.buffer = bytearray()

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
        def match(line):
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

    def standby(self):
        self.ask("STANDBY",lambda x:x if x.startswith("Radio is in standby on channel ") else None,12)

    def stop(self):
        if self.active:
            self.ask("STOP", lambda line: line if line in {
                "Radio is already in standby.", "Stop complete. Radio is in standby."} else None, 14)
            if self.status().get("state") != "Standby":
                raise BenchError("STOP did not return the board to standby")
            self.active=False

    def identify(self):
        hello=self.object("HELLO","rf3_protocol")
        self.build=hello.get("build","")
        if self.build not in BUILDS or hello.get("usb_host_sync") is not True:
            raise BenchError(f"Expected an R30 USB board, found {self.build or 'unknown'}")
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

    def prepare(self, repeats):
        if self.original is None or self.changed:
            raise BenchError("Invalid bench preparation")
        if repeats not in (1,2,3):
            raise BenchError("Invalid repeat count")
        self.identify()  # Refresh the idle-state check just before taking control.
        self.changed=True
        self.standby()
        s=self.status()
        if s.get("state")!="Standby" or s.get("air_rate_kbps") not in (250,1000,2000) or s.get("ack_group") not in (1,3):
            raise BenchError("Could not read starting radio settings")
        for k in ("air_rate_kbps","ack_group","channel","power"):
            self.original[k]=s[k]
        listing=self.object("STORAGE LIST 0","storage")["storage"]
        budget=(len(PRESETS)*repeats+1)*(SIZE+512)+8192
        if listing.get("op")!="list" or listing.get("capacity",0)-listing.get("used",0)<budget:
            raise BenchError(f"{self.build} needs about {budget//1024} KiB free for the test files")
        try:
            reply = self.ask(cmd.download_begin_hex_command(NAME),
                             lambda line: line.split() if line.startswith("DOWNLOAD READYHEX ") else None)
        except BenchError as exc:
            if str(exc) != "DOWNLOAD ERROR file_not_found_or_too_large":
                raise
        else:
            self.downloading = True
            self.line("DOWNLOAD CANCEL", "DOWNLOAD CANCELLED")
            self.downloading = False
            expected = [NAME.encode().hex(), str(SIZE), CRC_TEXT.lower()]
            if [field.lower() for field in reply[2:]] != expected:
                raise BenchError(f"{NAME} exists with different contents. Rename it to run the bench.")
            return
        self.line(cmd.upload_begin_command(NAME,SIZE,CRC,256,create_only=True),
                  f"UPLOAD READY {NAME} {SIZE} {CRC_TEXT} 256")
        self.uploading = True
        try:
            for seq,pos in enumerate(range(0,SIZE,256)):
                chunk=PAYLOAD[pos:pos+256]
                self.line(cmd.upload_data_command(seq,chunk),f"UPLOAD ACK {seq} {pos+len(chunk)}")
            replies={f"UPLOAD {tag} {NAME} {SIZE} {CRC_TEXT}" for tag in ("COMPLETE","STORED")}
            self.ask("UPLOAD END",lambda x:x if x in replies else None)
            self.uploading = False
        finally:
            if self.uploading:
                self.line("UPLOAD CANCEL","UPLOAD CANCELLED")
                self.uploading=False

    def channel(self, number):
        self.line(f"CHANNEL {number}",f"Radio reinitialized on channel {number}")

    def settings(self, rate, group):
        self.line(f"RATE {rate}",f"OK RATE {rate}")
        self.line(f"ACKGROUP {group}",f"OK ACKGROUP {group}")
        s=self.status()
        if (s.get("state"),s.get("air_rate_kbps"),s.get("ack_group"))!=("Standby",rate,group):
            raise BenchError("Rate or ACK group readback mismatch")
        return s

    def configure(self, rate, group):
        if (rate,group) not in PRESETS:
            raise BenchError("Unsupported preset")
        self.standby()
        if self.status()["channel"]!=0:
            self.channel(0)
        s=self.settings(rate,group)
        if s.get("channel")!=0:
            raise BenchError("Channel 0 readback failed")
        self.power(self.original["power"],s)

    def power(self, level, s):
        if s.get("power")!=level:
            self.ask(f"POWER {level}",lambda x:x if x.startswith(f"Packet TX power set to {level} ") else None)
            if self.status().get("power")!=level:
                raise BenchError("Power readback failed")

    def receive(self):
        self.active=True
        self.line("RX","RX listening on channel 0")
        s=self.status()
        if s.get("state")!="RxListening" or s.get("rx_no_ack") is not False:
            raise BenchError("Receiver did not confirm Reliable RX")

    def send(self):
        self.active=True
        command=cmd.stored_tx_command(NAME,identity=(SIZE,CRC))
        self.line(command,"OK "+command)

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
        orig=self.original
        if orig.get("air_rate_kbps") in (250,1000,2000) and orig.get("ack_group") in (1,3):
            if self.status()["channel"]!=orig["channel"]:
                self.channel(orig["channel"])
            s=self.settings(orig["air_rate_kbps"],orig["ack_group"])
            self.power(orig["power"],s)
            if orig.get("selected") and orig["selected"]!=s.get("selected"):
                command=cmd.select_stored_command(orig["selected"])
                self.line(command,"OK "+command)
        if orig["state"]=="RxListening" or orig.get("rx_no_ack") != self.status().get("rx_no_ack"):
            mode="RXNOACK" if orig.get("rx_no_ack") else "RX"
            self.line(mode,f"RX listening on channel {orig['channel']}")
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


def confirmed(tx,rx,prior_tx,prior_rx):
    tid=tx_id(tx.get("tx_id"))
    if not tid or tid in (prior_tx,prior_rx) or rx.get("rx_id")!=tid:
        return False
    packets=(SIZE+19)//20
    return (tx.get("tx_state")==rx.get("rx_state")=="Completed" and tx.get("peer_complete") is True and
            tx.get("tx_no_ack") is False and rx.get("rx_no_ack") is False and tx.get("tx_file")==NAME and
            tx.get("tx_bytes")==rx.get("rx_bytes")==f"{SIZE}/{SIZE}" and rx.get("rx_seq")==f"{packets}/{packets}" and
            tx.get("tx_crc32")==rx.get("rx_crc32")==CRC_TEXT and
            str(rx.get("rx_error","")).lower()=="none" and str(tx.get("tx_error","")).lower()=="none")


def run_matrix(a,b,repeats,stop,log,report_dir=None):
    report_dir=Path(report_dir or os.environ.get("RF3_LOG_DIR") or Path(os.environ.get("LOCALAPPDATA",Path.home()))/"RF3"/"logs")
    report_dir.mkdir(parents=True,exist_ok=True)
    path=report_dir/("RF3-Bench-"+time.strftime("%Y%m%d-%H%M%S")+"-"+uuid.uuid4().hex[:6]+".csv")
    log("Results: "+str(path))
    with path.open("x",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=FIELDS)
        writer.writeheader(); f.flush()
        names=[dev.identify() for dev in (a,b)]
        if set(names)!=BUILDS:
            raise BenchError("Select one R30 custom board and one R30 EBYTE board")
        results=[]
        for dev in (a,b):
            check_cancel(stop)
            dev.prepare(repeats)
        for rep in range(1,repeats+1):
            for rate,group in (PRESETS if rep%2 else reversed(PRESETS)):
                for tx,rx,src,dst in ((a,b,*names),(b,a,*reversed(names))):
                    check_cancel(stop)
                    row=dict(utc=datetime.now(timezone.utc).isoformat(),sender=src,receiver=dst,air_kbps=rate,ack_group=group,repeat=rep,result="Failed")
                    log(f"{src} → {dst}  |  {rate} kbps, ACK ×{group}, repeat {rep}")
                    try:
                        for dev in (tx,rx):
                            dev.configure(rate,group)
                        pre_tx=tx.status()["tx_id"];pre_rx=rx.status()["rx_id"]
                        rx.receive()
                        check_cancel(stop)
                        start=time.perf_counter()
                        tx.send()
                        while True:
                            check_cancel(stop)
                            t=tx.status(); r=rx.status()
                            elapsed=time.perf_counter()-start
                            row.update(tx_state=t.get("tx_state"), rx_state=r.get("rx_state"),
                                       rx_id=r.get("rx_id"), rx_bytes=r.get("rx_bytes"), rx_crc32=r.get("rx_crc32"))
                            fresh=tx_id(t.get("tx_id"))
                            if fresh and fresh!=pre_tx:
                                row.update(transfer_id=fresh,retries=t.get("tx_retries",""))
                                if t["tx_state"] in ("Failed","Cancelled") or (r["rx_id"]==fresh and r["rx_state"] in ("Failed","Cancelled")):
                                    raise BenchError(f"TX {t['tx_state']} ({t.get('tx_error')}); RX {r['rx_state']} ({r.get('rx_error')})")
                            if confirmed(t,r,pre_tx,pre_rx):
                                row.update(result="Verified",file_bytes=SIZE,crc32=CRC_TEXT,seconds=round(elapsed,3),Bps=round(SIZE/elapsed,1))
                                break
                            if elapsed>=150:
                                raise BenchError("150 s deadline without matching receiver confirmation")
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
                        log(f"{row['result']}: "+(f"{row['Bps']} B/s, {row['retries']} retries" if row['result']=='Verified' else row.get('detail','')))
                        failures = []
                        for dev in (tx, rx):
                            try:
                                dev.stop()
                            except Exception as exc:
                                failures.append(str(exc))
                        if failures:
                            raise BenchError("Stopped suite during cleanup: " + ", ".join(failures))
        for src in names:
            groups=[]
            for rate,group in PRESETS:
                passed=[x["Bps"] for x in results if x["sender"]==src and x["air_kbps"]==rate and x["ack_group"]==group and x['result']=='Verified']
                if passed:groups.append((len(passed),statistics.median(passed),rate,group))
            if groups:
                baseline = next((speed for _, speed, rate, group in groups if (rate, group) == (250, 1)), None)
                for count,speed,rate,group in sorted(groups, key=lambda item: item[1], reverse=True):
                    gain = f" ({100 * (speed / baseline - 1):+.1f}% vs 250/1)" if baseline else ""
                    log(f"{src}: {rate} kbps ACK x{group} - {count}/{repeats} verified, median {speed:.1f} B/s{gain}")
            else:log(src+": no verified transfers")
    return path
