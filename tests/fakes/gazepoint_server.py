"""A stand-in for Gazepoint Control that speaks the Open Gaze API v2.0 the way the document describes it.

Reference: Gazepoint, "Open Gaze API by Gazepoint, Version 2.0", https://www.gazept.com/dl/Gazepoint_API_v2.0.pdf
(section numbers below). What it does, as the document says Gazepoint Control does:

* TCP server (default port 4242, §2.1); every XML line ends with CR LF (§2.4);
* ``<SET ID=".." STATE="1" />`` / ``<GET ID=".." />`` answered with ``<ACK ID=".." ... />``, or ``<NACK ID=".." />``
  for a variable it doesn't know (§2.2, §2.3);
* the ENABLE_SEND_* variables choose the fields of each ``<REC ... />`` (§3.2-3.14, §5), in the document's order;
  TIME = seconds since start *or the last calibration* (§5.2), TIME_TICK = a CPU tick counter (§5.3) whose rate
  GET TIME_TICK_FREQUENCY returns as the document's example does (the double's bit pattern as an integer, §3.25);
* USER_DATA is a variable: every following record carries its value until it is changed (§3.23, §5.13);
* calibration: CALIBRATE_CLEAR / ADDPOINT / RESET (§3.20-3.22), CALIBRATE_SHOW, CALIBRATE_START → CAL records
  CALIB_START_PT / CALIB_RESULT_PT per point and a final CALIB_RESULT with per-point LX/LY/LV/RX/RY/RV (§4),
  CALIBRATE_RESULT_SUMMARY with AVE_ERROR and VALID_POINTS (§3.19); ``doc_quirks=True`` reproduces the document's
  example literally (``ID=" CALIB_START_PT"``, missing closing quotes in CALIB_RESULT);
* TCP like a real network: records are sent in batches and the bytes are cut at random places, so a read can end
  in the middle of a tag and one read can hold several records.

The simulated participant looks at ``server.look_at`` (screen fractions), with noise and a blink every 3 s;
``server.drop()`` cuts the connection (tracker unplugged / Gazepoint Control closed).

Run on its own: ``python tests/fakes/gazepoint_server.py --port 4242`` (Ctrl+C to stop).
"""

from __future__ import annotations

import math
import random
import socket
import struct
import threading
import time
from typing import Any

PRODUCT = "GP3HD"


def _freq_as_doc(freq: float) -> str:
    return str(struct.unpack("<q", struct.pack("<d", float(freq)))[0])


class FakeGazepoint:
    def __init__(self, port: int = 0, srate: float = 150.0, product: str = PRODUCT, drift_ppm: float = 0.0,
                 tick_freq: float = 3330093.0, tick_format: str = "double_bits", calibration: str = "good",
                 unsupported: tuple[str, ...] = (), doc_quirks: bool = False, seed: int = 1,
                 cal_point_time: float = 0.05, screen: tuple[int, int] = (1920, 1080), chunking: bool = True):
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", port))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        self.srate = srate
        self.product = product
        self.drift = drift_ppm * 1e-6
        self.tick_freq = tick_freq
        self.tick_format = tick_format
        self.calibration = calibration
        self.unsupported = set(unsupported)
        self.doc_quirks = doc_quirks
        self.rng = random.Random(seed)
        self.cal_point_time = cal_point_time
        self.screen = screen
        self.chunking = chunking
        self.look_at = (0.5, 0.5)
        self.blinks = True
        self.user = ""                      # USER_DATA, shared by all clients like Gazepoint Control's
        self.cal_points: list[tuple[float, float]] = [(0.5, 0.5), (0.85, 0.15), (0.85, 0.85), (0.15, 0.85), (0.15, 0.15)]
        self.cal_summary = {"AVE_ERROR": "0.00", "VALID_POINTS": "0"}
        self.t_epoch = time.monotonic()     # TIME counts from here; reset by a calibration (§5.2)
        self.tick_offset = 2096547271623    # §5.3 example value
        self.received: list[str] = []
        self.sent_users: list[tuple[float, str]] = []    # (arrival monotonic time, USER) of records with a USER
        self.calibrating = False
        self._stop = threading.Event()
        self._conns: list[socket.socket] = []
        self._lock = threading.Lock()
        self.n_records = 0
        threading.Thread(target=self._accept, daemon=True, name="fake-gazepoint").start()

    # ------------------------------------------------------------------ clocks
    def now_time(self) -> float:
        return time.monotonic() - self.t_epoch

    def now_tick(self) -> int:
        return self.tick_offset + int(time.monotonic() * (1 + self.drift) * self.tick_freq)

    # ------------------------------------------------------------------ server
    def _accept(self) -> None:
        self.srv.settimeout(0.1)
        while not self._stop.is_set():
            try:
                conn, _ = self.srv.accept()
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # stream records without Nagle delays
            except (socket.timeout, OSError):
                continue
            with self._lock:
                self._conns.append(conn)
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self.drop()
        try:
            self.srv.close()
        except OSError:
            pass

    def drop(self) -> None:
        """Cut every connection at once (as when Gazepoint Control is closed)."""
        with self._lock:
            conns, self._conns = self._conns, []
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                c.close()
            except OSError:
                pass

    def _client(self, conn: socket.socket) -> None:
        st = {"enable": set(), "data": False, "cnt": 0, "next": time.monotonic(), "out": [], "lock": threading.Lock()}
        conn.settimeout(0.002)
        buf = ""
        try:
            while not self._stop.is_set():
                try:
                    data = conn.recv(4096)
                    if not data:
                        break
                    buf += data.decode(errors="replace")
                except socket.timeout:
                    pass
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    line = line.strip()
                    if line:
                        self.received.append(line)
                        self._command(line, st)
                if st["data"]:
                    now = time.monotonic()
                    while st["next"] <= now:
                        self._put(st, self._record(st))
                        st["next"] += 1.0 / self.srate
                self._flush(conn, st)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _put(st: dict[str, Any], text: str) -> None:
        with st["lock"]:
            st["out"].append(text)

    def _flush(self, conn: socket.socket, st: dict[str, Any]) -> None:
        with st["lock"]:
            out, st["out"] = st["out"], []
        if not out:
            return
        payload = "".join(out).encode()
        if not self.chunking or len(payload) < 8:
            conn.sendall(payload)
            return
        i = 0
        while i < len(payload):          # cut anywhere, even inside a tag or a value
            n = self.rng.randint(1, max(2, len(payload) // 2))
            conn.sendall(payload[i:i + n])
            i += n
            if self.rng.random() < 0.3:
                time.sleep(0.0005)

    # ------------------------------------------------------------------ commands
    @staticmethod
    def _attrs(line: str) -> dict[str, str]:
        import re
        return dict(re.findall(r'(\w+)\s*=\s*"([^"]*)"', line))

    def _ack(self, st, ident: str, **attrs: Any) -> None:
        a = "".join(f' {k}="{v}"' for k, v in attrs.items())
        self._put(st, f'<ACK ID="{ident}"{a} />\r\n')

    def _nack(self, st, ident: str) -> None:
        self._put(st, f'<NACK ID="{ident}" />\r\n')

    def _command(self, line: str, st: dict[str, Any]) -> None:
        verb = "SET" if line.startswith("<SET") else "GET" if line.startswith("<GET") else ""
        a = self._attrs(line)
        ident = a.get("ID", "")
        if not verb or not ident or ident in self.unsupported:
            self._nack(st, ident)
            return
        state = a.get("STATE", a.get("VALUE"))
        if ident.startswith("ENABLE_SEND_"):
            if ident not in ENABLE_IDS:
                self._nack(st, ident)
                return
            if verb == "SET":
                on = state == "1"
                if ident == "ENABLE_SEND_DATA":
                    st["data"] = on
                    st["next"] = time.monotonic()
                elif on:
                    st["enable"].add(ident)
                else:
                    st["enable"].discard(ident)
            cur = st["data"] if ident == "ENABLE_SEND_DATA" else ident in st["enable"]
            self._ack(st, ident, STATE=int(cur))
        elif ident == "USER_DATA":
            if verb == "SET":
                self.user = a.get("VALUE", "")
            self._ack(st, ident, VALUE=self.user)
        elif ident == "CALIBRATE_CLEAR":
            if verb == "SET":
                self.cal_points = []
            self._ack(st, ident, PTS=len(self.cal_points))
        elif ident == "CALIBRATE_RESET":
            if verb == "SET":
                self.cal_points = [(0.5, 0.5), (0.85, 0.15), (0.85, 0.85), (0.15, 0.85), (0.15, 0.15)]
            self._ack(st, ident, PTS=len(self.cal_points))
        elif ident == "CALIBRATE_ADDPOINT":
            if verb == "SET":
                self.cal_points.append((float(a["X"]), float(a["Y"])))
            pts = "".join(f' X{i}="{x:.5f}" Y{i}="{y:.5f}"' for i, (x, y) in enumerate(self.cal_points, 1))
            self._put(st, f'<ACK ID="CALIBRATE_ADDPOINT" PTS="{len(self.cal_points)}"{pts} />\r\n')
        elif ident in ("CALIBRATE_SHOW", "TRACKER_DISPLAY"):
            self._ack(st, ident, STATE=state or "0")
        elif ident == "CALIBRATE_START":
            self._ack(st, ident, STATE=state or "0")
            if verb == "SET" and state == "1" and not self.calibrating:
                self.calibrating = True
                threading.Thread(target=self._run_calibration, args=(st,), daemon=True).start()
            elif verb == "SET" and state == "0":
                self.calibrating = False
        elif ident in ("CALIBRATE_TIMEOUT", "CALIBRATE_DELAY"):
            if verb == "SET":
                try:
                    self.cal_point_time = min(float(state), 0.2)
                except (TypeError, ValueError):
                    pass
            self._ack(st, ident, VALUE=state or "1.25")
        elif ident == "CALIBRATE_RESULT_SUMMARY":
            self._ack(st, ident, **self.cal_summary)
        elif ident == "TIME_TICK_FREQUENCY":
            f = _freq_as_doc(self.tick_freq) if self.tick_format == "double_bits" else str(int(self.tick_freq))
            self._ack(st, ident, FREQ=f)
        elif ident == "SCREEN_SIZE":
            self._ack(st, ident, X=0, Y=0, WIDTH=self.screen[0], HEIGHT=self.screen[1])
        elif ident == "CAMERA_SIZE":
            self._ack(st, ident, WIDTH=752, HEIGHT=480)
        elif ident == "PRODUCT_ID":
            self._ack(st, ident, VALUE=self.product)
        elif ident == "SERIAL_ID":
            self._ack(st, ident, VALUE="123456789")
        elif ident == "COMPANY_ID":
            self._ack(st, ident, VALUE="GAZEPOINT")
        elif ident == "API_ID":
            self._ack(st, ident, VALUE="2.0")
        else:
            self._nack(st, ident)

    # ------------------------------------------------------------------ data
    def _gaze(self, t: float) -> tuple[float, float, bool]:
        blink = self.blinks and (t % 3.0) > 2.85
        x = self.look_at[0] + self.rng.gauss(0, 0.004)
        y = self.look_at[1] + self.rng.gauss(0, 0.004)
        return x, y, not blink and not self.calibrating

    def _record(self, st: dict[str, Any]) -> str:
        en = st["enable"]
        t = self.now_time()
        x, y, ok = self._gaze(time.monotonic())
        v = int(ok)
        f = []
        if "ENABLE_SEND_COUNTER" in en:
            st["cnt"] += 1
            f.append(f'CNT="{st["cnt"]}"')
        if "ENABLE_SEND_TIME" in en:
            f.append(f'TIME="{t:.5f}"')
        if "ENABLE_SEND_TIME_TICK" in en:
            f.append(f'TIME_TICK="{self.now_tick()}"')
        if "ENABLE_SEND_POG_FIX" in en:
            f.append(f'FPOGX="{x if ok else 0:.5f}" FPOGY="{y if ok else 0:.5f}" FPOGS="{max(0.0, t - 0.2):.5f}" '
                     f'FPOGD="0.20000" FPOGID="{int(t / 0.3)}" FPOGV="{v}"')
        if "ENABLE_SEND_POG_LEFT" in en:
            f.append(f'LPOGX="{x - 0.003 if ok else 0:.5f}" LPOGY="{y if ok else 0:.5f}" LPOGV="{v}"')
        if "ENABLE_SEND_POG_RIGHT" in en:
            f.append(f'RPOGX="{x + 0.003 if ok else 0:.5f}" RPOGY="{y if ok else 0:.5f}" RPOGV="{v}"')
        if "ENABLE_SEND_POG_BEST" in en:
            f.append(f'BPOGX="{x if ok else 0:.5f}" BPOGY="{y if ok else 0:.5f}" BPOGV="{v}"')
        pd = 15.2 + 0.5 * math.sin(t)
        if "ENABLE_SEND_PUPIL_LEFT" in en:
            f.append(f'LPCX="0.40525" LPCY="0.32822" LPD="{pd if ok else 0:.5f}" LPS="1.04834" LPV="{v}"')
        if "ENABLE_SEND_PUPIL_RIGHT" in en:
            f.append(f'RPCX="0.79375" RPCY="0.54131" RPD="{pd - 2 if ok else 0:.5f}" RPS="1.12750" RPV="{v}"')
        if "ENABLE_SEND_EYE_LEFT" in en:
            f.append(f'LEYEX="-0.04796" LEYEY="0.00305" LEYEZ="0.69235" LPUPILD="0.00350" LPUPILV="{v}"')
        if "ENABLE_SEND_EYE_RIGHT" in en:
            f.append(f'REYEX="0.04321" REYEY="0.00213" REYEZ="0.66543" RPUPILD="0.00340" RPUPILV="{v}"')
        if "ENABLE_SEND_PUPILMM" in en:
            f.append(f'LPMM="{3.5 if ok else 0:.5f}" LPMMV="{v}" RPMM="{3.4 if ok else 0:.5f}" RPMMV="{v}"')
        if "ENABLE_SEND_CURSOR" in en:
            f.append('CX="0.12500" CY="0.32500" CS="0"')
        if "ENABLE_SEND_USER_DATA" in en:
            f.append(f'USER="{self.user}"')
            if self.user:
                self.sent_users.append((time.monotonic(), self.user))
        self.n_records += 1
        return "<REC " + " ".join(f) + " />\r\n"

    # ------------------------------------------------------------------ calibration (§4)
    def _point_result(self, i: int, x: float, y: float) -> tuple[float, float, int, float, float, int]:
        q = self.calibration
        if q == "fail":
            return 0.0, 0.0, 0, 0.0, 0.0, 0
        err = 0.004 if q == "good" else 0.06
        lv = rv = 1
        if q == "poor" and i in (2, 4):
            lv = rv = 0
        return (x + self.rng.uniform(-err, err), y + self.rng.uniform(-err, err), lv,
                x + self.rng.uniform(-err, err), y + self.rng.uniform(-err, err), rv)

    def _run_calibration(self, st: dict[str, Any]) -> None:
        q_id = ' ' if self.doc_quirks else ''
        parts, errs, valid = [], [], 0
        for i, (x, y) in enumerate(self.cal_points, 1):
            if not self.calibrating:
                return
            self._put(st, f'<CAL ID="{q_id if i > 1 else ""}CALIB_START_PT" PT="{i}" CALX="{x:.4f}" CALY="{y:.4f}" />\r\n')
            time.sleep(self.cal_point_time)
            self._put(st, f'<CAL ID="{q_id if i > 1 else ""}CALIB_RESULT_PT" PT="{i}" CALX="{x:.4f}" CALY="{y:.4f}" />\r\n')
            lx, ly, lv, rx, ry, rv = self._point_result(i, x, y)
            q = '' if self.doc_quirks else '"'       # the document's example leaves these quotes out
            parts.append(f'CALX{i}="{x:.5f}" CALY{i}="{y:.5f}" LX{i}="{lx:.5f}" LY{i}="{ly:.5f}{q} LV{i}="{lv}" '
                         f'RX{i}="{rx:.5f}" RY{i}="{ry:.5f}{q} RV{i}="{rv}"')
            if lv or rv:
                valid += 1
                errs.append(math.hypot((lx - x) * self.screen[0], (ly - y) * self.screen[1]))
        self._put(st, '<CAL ID="CALIB_RESULT" ' + " ".join(parts) + " />\r\n")
        self.cal_summary = {"AVE_ERROR": f"{(sum(errs) / len(errs)) if errs else 0:.2f}", "VALID_POINTS": str(valid)}
        self.t_epoch = time.monotonic()           # TIME restarts after a calibration (§5.2)
        self.calibrating = False


ENABLE_IDS = {"ENABLE_SEND_DATA", "ENABLE_SEND_COUNTER", "ENABLE_SEND_TIME", "ENABLE_SEND_TIME_TICK",
              "ENABLE_SEND_POG_FIX", "ENABLE_SEND_POG_LEFT", "ENABLE_SEND_POG_RIGHT", "ENABLE_SEND_POG_BEST",
              "ENABLE_SEND_PUPIL_LEFT", "ENABLE_SEND_PUPIL_RIGHT", "ENABLE_SEND_EYE_LEFT", "ENABLE_SEND_EYE_RIGHT",
              "ENABLE_SEND_CURSOR", "ENABLE_SEND_USER_DATA", "ENABLE_SEND_PUPILMM"}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=4242)
    ap.add_argument("--rate", type=float, default=150.0)
    ap.add_argument("--calibration", default="good", choices=["good", "poor", "fail"])
    ap.add_argument("--product", default=PRODUCT)
    args = ap.parse_args()
    srv = FakeGazepoint(port=args.port, srate=args.rate, calibration=args.calibration, product=args.product)
    print(f"fake Gazepoint Control on 127.0.0.1:{srv.port}", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.stop()
