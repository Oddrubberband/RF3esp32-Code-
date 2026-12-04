"""Exercise real send/receive paths with loss, duplicates and mismatched modes."""
import argparse
import os
from pathlib import Path
import subprocess
from test_no_ack_runtime import harness

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--compiler", default=r"C:\msys64\ucrt64\bin\g++.exe")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--selective", action="store_true", help="Exercise R39 bitmap ACK and adaptive fault cases")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    source = harness(root).split("int main(int argc,char** argv){")[0]
    source = "#include <deque>\n#include <functional>\n" + source
    source = source.replace("class FakeRadioManager {\npublic:", """class FakeRadioManager {
public:
    std::function<void(const ProtocolV2::Frame&)> wire;
    std::deque<ProtocolV2::Frame> inbox;""")
    source = source.replace("sent_frames.push_back(f);", "sent_frames.push_back(f);if(wire)wire(f);")
    source = source.replace("bool hasPendingRx(){return false;}", "bool hasPendingRx(){return !inbox.empty();}")
    source = source.replace("bool receivePayload(uint8_t*,size_t,size_t&){return false;}", """bool receivePayload(uint8_t* p,size_t capacity,size_t& n){
        if(inbox.empty() || capacity < 32)return false;
        auto frame=inbox.front();inbox.pop_front();n=32;std::copy(frame.begin(),frame.end(),p);return true;}""")
    source += (Path(__file__).with_name("selective_link_cases.cpp" if args.selective else "grouped_link_cases.cpp")).read_text()
    src = out / "grouped_link.cpp"
    src.write_text(source)
    legacy = (root / "test/fixtures/legacy_v2/include/protocol_v2.hpp").read_text()
    (out/"legacy_protocol_v2.hpp").write_text(legacy.replace("ProtocolV2","LegacyProtocolV2"))
    env = os.environ.copy()
    env["PATH"] = str(Path(args.compiler).parent) + os.pathsep + env["PATH"]
    custom = root.name.startswith("custom")
    pins = (17,27,16) if custom else (27,5,26)
    flags = [f"-DRF3_HARDWARE_PROFILE_ID={1 if custom else 2}", "-DRF3_BLUETOOTH_CONTROL_ENABLED=1"]
    flags += [f"-DNRF24_{key}_PIN={val}" for key,val in zip(("CE","CSN","IRQ","SCK","MOSI","MISO"),(*pins,18,23,19))]
    if not custom: flags.append("-DRF3_USB_EBYTE=1")
    exe = out/"grouped_link.exe"
    subprocess.run([args.compiler,"-std=c++17","-O1","-Wall","-Wextra","-Werror","-I",str(root/"include"),*flags,str(src),"-o",str(exe)],env=env,check=True)
    subprocess.run([str(exe),str(out/"files")],env=env,check=True)

