"""Single-use, paired control link. RF payloads are generated locally on both PCs."""
import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import time

from rf3_gui.app.bench import BenchError, PRESETS, ALL_PRESETS, SIZES, check_cancel

OPS={"expect_receive":1,"begin_pair":1,"stage":0,"clean_pair":0,"identify":0,"prepare":1,"configure":3,"receive_space":0,"receive":0,"send":0,"status":0,"stop":0,"restore":0}
STATUS_KEYS=("state","tx_id","rx_id","tx_state","rx_state","peer_complete","tx_file","tx_no_ack",
             "rx_last","rx_no_ack","tx_bytes","rx_bytes","rx_seq","tx_crc32","rx_crc32","tx_error","rx_error","tx_retries","tx_window_peak","tx_window_last","tx_repair_frames")


# Either PC can spend a full upload at its local serial port without LAN traffic.
# Each chunk still has its own serial deadline and socket reads check cancellation.
STAGING_TIMEOUT = 180 + ((max(SIZES) + 255) // 256) * 8
LIVE_DISPLAY = " | live TX display available"

class Wire:
    def __init__(self,sock,stop):
        self.sock=sock
        self.stop=stop
        self.buf=bytearray()
        self.key=b""
        self.tx=self.rx=0
        sock.settimeout(.4)

    def write(self,value):
        packet=json.dumps(value,separators=(",",":"),allow_nan=False).encode()+b"\n"
        if len(packet)>8192:raise BenchError("Control message too large")
        self.sock.sendall(packet)

    def read(self,seconds=45):
        deadline=time.monotonic()+seconds
        while b"\n" not in self.buf:
            check_cancel(self.stop)
            if time.monotonic()>deadline:raise BenchError("Bench peer timed out")
            try:data=self.sock.recv(4096)
            except socket.timeout:continue
            if not data:raise BenchError("Bench peer disconnected")
            self.buf.extend(data)
            if len(self.buf)>16384:raise BenchError("Invalid bench control frame")
        line,_,tail=self.buf.partition(b"\n"); self.buf=bytearray(tail)
        if len(line)>8192:raise BenchError("Invalid bench control frame")
        return json.loads(line)

    def signed(self,value,direction):
        payload=json.dumps([self.tx,direction,value],separators=(",",":"),allow_nan=False)
        self.write([payload,hmac.digest(self.key,payload.encode(),"sha256").hex()])
        self.tx+=1

    def receive(self,direction,seconds=45):
        payload,mac=self.read(seconds)
        if not hmac.compare_digest(hmac.digest(self.key,payload.encode(),"sha256").hex(),mac):
            raise BenchError("Bench message authentication failed")
        seq,side,data=json.loads(payload)
        if (seq,side)!=(self.rx,direction):raise BenchError("Unexpected bench message sequence")
        self.rx+=1
        return data


def secret_key(code,nonce):
    if not isinstance(nonce,str) or len(nonce)!=48:raise BenchError("Invalid pairing challenge")
    return hmac.digest(bytes.fromhex(code),b"RF3-bench-v1"+bytes.fromhex(nonce),hashlib.sha256)


class Peer:
    def __init__(self,address,stop):
        self.live_display = False
        self.receiving_upload_progress = False
        endpoint,code=address.strip().split("/")
        host,port=endpoint.split(":")
        ipaddress.IPv4Address(host)
        if len(code)!=32:raise BenchError("Paste the full pairing address from Arm Receiver")
        self.sock=socket.create_connection((host,int(port)),timeout=5)
        try:
            self.wire=Wire(self.sock,stop)
            self.wire.key=secret_key(code,self.wire.read(5))
            self.wire.signed("join","client")
            if self.wire.receive("peer")!="armed-r39-five-sizes":raise BenchError("Paired bench tests require Field R39 on both PCs.")
        except BaseException:
            self.sock.close()
            raise

    def set_view(self, title, detail, percent):
        if self.live_display and not self.receiving_upload_progress:
            try:
                self.wire.signed(["display", [title[:256], detail[:768], percent]], "client")
            except OSError:
                # Keep an unavailable peer display from bypassing local board cleanup.
                self.live_display = False

    def __getattr__(self,name):
        if name not in OPS:raise AttributeError(name)
        def call(*args, on_upload=None):
            self.wire.signed([name,list(args)],"client")
            ok,value=self.wire.receive("peer", STAGING_TIMEOUT if name == "stage" else 180 if name in {"prepare", "send", "receive_space", "clean_pair"} else 45)
            while name == "stage" and self.live_display and ok == "uploaded":
                if type(value) is not int or not 0 <= value <= max(SIZES):
                    raise BenchError("Invalid upload progress")
                if on_upload:
                    self.receiving_upload_progress = True
                    try:
                        on_upload(value)
                    finally:
                        self.receiving_upload_progress = False
                ok, value = self.wire.receive("peer", STAGING_TIMEOUT)
            if not ok:raise BenchError(str(value))
            if name == "prepare" and isinstance(value, str) and value.endswith(LIVE_DISPLAY):
                self.live_display = True
                value = value.removesuffix(LIVE_DISPLAY)
            return value
        return call

    def close(self):
        self.sock.close()


def arm(board,host,stop,on_address,log,on_view=None):
    code=secrets.token_hex(16)
    with socket.socket() as listener:
        listener.bind((host,0));listener.listen(1);listener.settimeout(.4)
        on_address(f"{host}:{listener.getsockname()[1]}/{code}")
        log("Armed. Waiting for the coordinator to start.")
        while True:
            check_cancel(stop)
            try:conn,_=listener.accept()
            except socket.timeout:continue
            with conn:
                wire=Wire(conn,stop);nonce=secrets.token_hex(24)
                try:
                    wire.write(nonce);wire.key=secret_key(code,nonce)
                    if wire.receive("client")!="join":continue
                except (ValueError,TypeError,OSError,BenchError):
                    continue
                wire.signed("armed-r39-five-sizes","peer")
                log("Coordinator connected.")
                prepared=False
                shared_view = None
                sends=pairs=0
                while True:
                    request = wire.receive("client", STAGING_TIMEOUT)
                    if not isinstance(request, list) or len(request) != 2:
                        raise BenchError("Invalid bench request")
                    op, args = request
                    if op == "display":
                        if not (prepared and on_view and isinstance(args, list) and len(args) == 3
                                and isinstance(args[0], str) and len(args[0]) <= 256
                                and isinstance(args[1], str) and len(args[1]) <= 768
                                and type(args[2]) is int and -1 <= args[2] <= 100):
                            raise BenchError("Invalid bench display update")
                        shared_view = args
                        on_view(*args)
                        continue
                    if op not in OPS or not isinstance(args,list) or len(args)!=OPS[op]:
                        raise BenchError("Invalid bench operation")
                    try:
                        if op=="prepare":
                            if prepared or type(args[0]) is not int or args[0] not in (1,2,3):raise BenchError("Invalid repeat count")
                            budget=len(PRESETS)*len(SIZES)*args[0]
                        if op=="begin_pair":
                            if not prepared or type(args[0]) is not int or args[0] not in SIZES or pairs >= budget:
                                raise BenchError("Invalid file pair")
                            pairs += 1
                        if op=="configure" and (tuple(args) not in ALL_PRESETS or not all(type(a) is int for a in args)):
                            raise BenchError("Invalid preset")
                        if op not in ("identify","prepare","restore") and not prepared:raise BenchError("Peer is not prepared")
                        if op=="identify" and prepared:raise BenchError("Session already started")
                        if op=="send":
                            sends+=1
                            if sends>budget:raise BenchError("Peer run limit reached")
                        if op == "stage" and shared_view:
                            def upload_progress(written):
                                on_view(shared_view[0], f"Uploading to sender storage · {written:,}/{board.size:,} bytes", -1)
                                wire.signed(["uploaded", written], "peer")
                            value = board.stage(on_upload=upload_progress)
                        else:
                            value=getattr(board,op)(*args)
                        if op=="prepare":
                            prepared=True
                            if on_view:
                                value += LIVE_DISPLAY
                        if op=="status":value={k:value.get(k) for k in STATUS_KEYS}
                        elif op in ("send","receive","configure"):log(f"{op.capitalize()} {' '.join(map(str,args))}".rstrip())
                        wire.signed([True,value],"peer")
                    except (OSError,BenchError,ValueError) as exc:
                        wire.signed([False,str(exc)],"peer")
                    if op=="restore":return
