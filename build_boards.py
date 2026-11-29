"""Validate both PlatformIO outputs and stage the manual flash package."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
TARGETS = (
    ("custom-pcb-sense","rf3_custom_sense","RF3-R30-CUSTOM"),
    ("devboard-ebyte","rf3_usb_ebyte","RF3-R30-EBYTE"),
)
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--build",action="store_true")
    parser.add_argument("--board", choices=("custom", "ebyte"))
    parser.add_argument("--spi-mhz", type=int, choices=(1, 2), default=1,
                        help="ESP32-to-radio SPI clock for this build")
    args = parser.parse_args()
    selected = {"custom": "custom-pcb-sense", "ebyte": "devboard-ebyte"}.get(args.board)
    for folder, env, version in TARGETS:
        if selected and folder != selected:
            continue
        base = ROOT/"boards"/folder
        build_env = env if args.spi_mhz == 1 else env + "_spi2"
        build_dir = base / ".pio" / "build"
        environment = os.environ.copy()
        if environment.get("PLATFORMIO_BUILD_DIR"):
            build_dir = base / Path(environment["PLATFORMIO_BUILD_DIR"])
        elif os.name == "nt" and len(str(build_dir)) > 100:
            # ESP-IDF's bootloader CMake reply names can exceed Win32 MAX_PATH.
            # Separate checkouts and board projects must have independent caches.
            key = hashlib.sha256(os.path.normcase(str(base)).encode()).hexdigest()[:12]
            build_dir = Path(os.environ["LOCALAPPDATA"]) / "RF3Build" / key
        environment["PLATFORMIO_BUILD_DIR"] = str(build_dir)
        if args.build:
            # sdkconfig_path stays project-local when the build cache is relocated.
            (base / ".pio").mkdir(exist_ok=True)
            print(f"PlatformIO build directory: {build_dir}", flush=True)
            subprocess.run([sys.executable,"-m","platformio","run","-d",str(base),"-e",build_env],
                           check=True, env=environment)
        source = build_dir / build_env
        target = base/"firmware"/env
        target.mkdir(exist_ok=True,parents=True)
        hashes = {}
        for name in ("bootloader.bin","partitions.bin","firmware.bin"):
            raw = (source/name).read_bytes()
            if name != "partitions.bin":
                if raw[0]!=0xe9 or raw[23]!=1 or hashlib.sha256(raw[:-32]).digest()!=raw[-32:]:
                    raise ValueError(f"{env}/{name}: invalid ESP image or appended SHA256")
            if name == "firmware.bin":
                if raw[48:80].split(b"\0")[0].decode()!=version or len(raw)>0x180000:
                    raise ValueError(f"{env}: wrong application version or size")
                if version.encode() not in raw[256:]:
                    raise ValueError(f"{env}: missing runtime build identity")
            if name == "partitions.bin":
                entries = {raw[p+12:p+28].split(b"\0")[0]: (int.from_bytes(raw[p+4:p+8],"little"),int.from_bytes(raw[p+8:p+12],"little"))
                           for p in range(0,len(raw)-31,32) if raw[p:p+2]==b"\xaa\x50"}
                if entries.get(b"factory")!=(0x10000,0x180000) or entries.get(b"spiffs")!=(0x190000, 0xe70000 if folder.startswith("custom") else 0x270000):
                    raise ValueError(f"{env}: partition mismatch")
            (target/name).write_bytes(raw)
            hashes[name] = hashlib.sha256(raw).hexdigest().upper()
        (base/"Firmware_Images.json").write_text(json.dumps({"Current":{env:hashes},"Build":version,"SpiClockMHz":args.spi_mhz},indent=2))
        print(env,version,hashes)
if __name__=="__main__":
    main()
