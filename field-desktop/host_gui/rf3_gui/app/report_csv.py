"""Keep complete directional report histories independently of the scrolling plot."""
import csv
import heapq
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path


from rf3_gui.app.delivery import DeliveryBook, FIELDS, COLUMNS as SUMMARY_COLUMNS

COLUMNS = (
    "timestamp_utc", "source", "direction", "transfer_id", "phase", "packet_number",
    "total_packets", "file_crc32_hex", "payload_bytes", "total_bytes", "tx_retries",
    "elapsed_s", "recent_Bps", "average_Bps", "payload_eta_s", "rx_attempt",
) + FIELDS + ("air_rate_kbps", "ack_group", "tx_retry_early", "tx_retry_timeout",
              "tx_retry_transport", "tx_retry_nack", "tx_last_data_seq", "terminal_error")


class ReportCapture:
    def __init__(self):
        self.streams = {}
        self.delivery = DeliveryBook()
        self.performance_by_row = {}

    def record(self, direction, trace, details):
        sample = trace.points[-1]
        row = dict(details, timestamp_utc=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                   direction=direction, transfer_id=trace.identity, phase=trace.phase,
                   payload_bytes=sample.count, total_bytes=trace.total, rx_attempt=trace.attempt or None)
        metrics = (sample.t - trace.average_start, sample.rate,
                   trace.average_rate(sample.t), trace.eta(sample.t))
        for name, value in zip(("elapsed_s", "recent_Bps", "average_Bps", "payload_eta_s"), metrics):
            row[name] = round(value, 3) if value is not None else None
        if direction not in self.streams:
            stream = tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode="w+",
                                                  encoding="utf-8", newline="")
            csv.writer(stream).writerow(COLUMNS)
            self.streams[direction] = stream
        csv.DictWriter(self.streams[direction], COLUMNS).writerow(row)

    def save(self, direction, path):
        stream = self.streams.get(direction)
        streams = tuple(self.streams.values()) if direction == "Both" else ((stream,) if stream else ())
        positions = [item.tell() for item in streams]
        path = Path(path)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="",
                                             dir=path.parent, delete=False) as output:
                temporary = Path(output.name)
                columns = COLUMNS if direction else (*SUMMARY_COLUMNS, "elapsed_s", "average_Bps", "terminal_error")
                writer = csv.DictWriter(output, columns)
                if direction == "Both":
                    writer.writeheader()
                    for item in streams:
                        item.seek(0)
                    writer.writerows(heapq.merge(*(csv.DictReader(item) for item in streams),
                                                 key=lambda row: row["timestamp_utc"]))
                elif stream:
                    stream.seek(0)
                    shutil.copyfileobj(stream, output)
                else:
                    writer.writeheader()
                for row in self.delivery.export_rows(None if direction == "Both" else direction):
                    key = tuple(row[k] for k in ("board","direction","mode","transfer_id","observation_id"))
                    if key in self.performance_by_row:
                        elapsed, rate, error = self.performance_by_row[key]
                        row.update(elapsed_s=round(elapsed,3), average_Bps=round(rate,3) if rate is not None else None,
                                   terminal_error=error)
                    writer.writerow(row)
            os.replace(temporary, path)
        finally:
            for item, position in zip(streams, positions):
                item.seek(position)
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def close(self, *_):
        for stream in self.streams.values():
            stream.close()
        self.streams.clear()
