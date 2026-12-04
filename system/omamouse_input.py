#!/usr/bin/env python3
import errno
import fcntl
import glob
import json
import os
import re
import select
import signal
import socket
import struct
import sys
import time

DEFAULT_SOCKET = "/run/omamouse/events.sock"
SEATS_DIR = "/run/systemd/seats"
SESSIONS_DIR = "/run/systemd/sessions"
RESCAN_S = 2.0
SEAT_POLL_S = 0.05
MAX_CLIENTS = 8
HI_RES_STEP = 120
TAP_MAX_DURATION_S = 0.22

EV_KEY = 0x01
EV_REL = 0x02
EV_ABS = 0x03

BTN_LEFT = 0x110
BTN_RIGHT = 0x111
BTN_MIDDLE = 0x112
BTN_SIDE = 0x113
BTN_EXTRA = 0x114
BTN_TOUCH = 0x14A
BTN_TOOL_DOUBLETAP = 0x14D
BTN_TOOL_TRIPLETAP = 0x14E

REL_HWHEEL = 0x06
REL_WHEEL = 0x08
REL_WHEEL_HI_RES = 0x0B
REL_HWHEEL_HI_RES = 0x0C

ABS_X = 0x00
ABS_Y = 0x01

ABSINFO_STRUCT = struct.Struct("iiiiii")
INPUT_EVENT_STRUCT = struct.Struct("llHHi")
PEERCRED_STRUCT = struct.Struct("3i")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")

BUTTON_DOWN_MAP = {
    BTN_LEFT: "left_down",
    BTN_RIGHT: "right_down",
    BTN_MIDDLE: "middle_down",
    BTN_SIDE: "side_down",
    BTN_EXTRA: "side_down",
}
BUTTON_UP_MAP = {
    BTN_LEFT: "left_up",
    BTN_RIGHT: "right_up",
    BTN_MIDDLE: "middle_up",
    BTN_SIDE: "side_up",
    BTN_EXTRA: "side_up",
}


def ioc_read(nr, size):
    return (2 << 30) | (size << 16) | (0x45 << 8) | nr


def test_bit(buf, bit):
    byte_index = bit // 8
    if byte_index >= len(buf):
        return False
    return bool((buf[byte_index] >> (bit % 8)) & 1)


def probe_evdev_device(path):
    fd = -1
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        ev_bits = bytearray(4)
        fcntl.ioctl(fd, ioc_read(0x20, len(ev_bits)), ev_bits)
        has_key = test_bit(ev_bits, EV_KEY)
        has_rel = test_bit(ev_bits, EV_REL)
        has_abs = test_bit(ev_bits, EV_ABS)

        is_pointer = False
        has_rel_wheel = False
        has_hi_res_wheel = False
        is_touchpad = False

        if has_key:
            key_bits = bytearray(96)
            fcntl.ioctl(fd, ioc_read(0x20 + EV_KEY, len(key_bits)), key_bits)
            if test_bit(key_bits, BTN_LEFT) or test_bit(key_bits, BTN_RIGHT):
                is_pointer = True
            if has_abs and test_bit(key_bits, BTN_TOUCH) and test_bit(key_bits, BTN_TOOL_DOUBLETAP):
                is_touchpad = True
                is_pointer = True

        if has_rel:
            rel_bits = bytearray(4)
            fcntl.ioctl(fd, ioc_read(0x20 + EV_REL, len(rel_bits)), rel_bits)
            if test_bit(rel_bits, REL_WHEEL):
                has_rel_wheel = True
                is_pointer = True
            if test_bit(rel_bits, REL_WHEEL_HI_RES):
                has_hi_res_wheel = True
                is_pointer = True

        if not is_pointer:
            os.close(fd)
            return None, False

        abs_x_span = 1000
        abs_y_span = 1000
        if is_touchpad:
            for axis, attr_name in ((ABS_X, "x"), (ABS_Y, "y")):
                abs_buf = bytearray(ABSINFO_STRUCT.size)
                try:
                    fcntl.ioctl(fd, ioc_read(0x40 + axis, len(abs_buf)), abs_buf)
                    _, amin, amax, _, _, _ = ABSINFO_STRUCT.unpack(abs_buf)
                    span = max(100, amax - amin)
                    if attr_name == "x":
                        abs_x_span = span
                    else:
                        abs_y_span = span
                except OSError:
                    pass

        name_buf = bytearray(128)
        try:
            fcntl.ioctl(fd, ioc_read(0x06, len(name_buf)), name_buf)
            name = bytes(name_buf).split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
        except OSError:
            name = os.path.basename(path)

        return {
            "path": path,
            "fd": fd,
            "name": name or os.path.basename(path),
            "has_rel_wheel": has_rel_wheel,
            "has_hi_res_wheel": has_hi_res_wheel,
            "hi_res_accum": 0,
            "hi_res_h_accum": 0,
            "is_touchpad": is_touchpad,
            "tp_scroll_step": max(24, abs_y_span // 20),
            "tp_tap_max_move": max(12, min(abs_x_span, abs_y_span) // 25),
            "tp_touching": False,
            "tp_double": False,
            "tp_triple": False,
            "tp_had_double": False,
            "tp_had_triple": False,
            "tp_had_click": False,
            "tp_touch_time": 0.0,
            "tp_start_x": None,
            "tp_start_y": None,
            "tp_last_x": None,
            "tp_last_y": None,
            "tp_max_dist": 0,
            "tp_scroll_accum": 0,
        }, False
    except OSError as exc:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        denied = exc.errno in (errno.EACCES, errno.EPERM)
        return None, denied


def parse_kv_file(path, limit=4096):
    values = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fp:
            raw = fp.read(limit)
    except OSError:
        return values
    for line in raw.splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def read_active_seat_uid(seats_dir=SEATS_DIR, sessions_dir=SESSIONS_DIR, seat="seat0"):
    seat_kv = parse_kv_file(os.path.join(seats_dir, seat))
    session_id = seat_kv.get("ACTIVE", "")
    uid_text = seat_kv.get("ACTIVE_UID", "")
    if not session_id or not uid_text or not SESSION_ID_RE.match(session_id):
        return None
    try:
        uid = int(uid_text)
    except ValueError:
        return None
    if uid < 0:
        return None
    session_path = os.path.join(sessions_dir, session_id)
    if os.path.isfile(session_path):
        sess_kv = parse_kv_file(session_path)
        if sess_kv.get("STATE") and sess_kv.get("STATE") != "active":
            return None
        if sess_kv.get("UID") and sess_kv.get("UID") != str(uid):
            return None
    return uid


def handle_pointer_event(dev, ev_type, code, value, emit_name, now=None):
    if ev_type == EV_KEY:
        if dev.get("is_touchpad"):
            if code == BTN_TOUCH:
                ts = time.monotonic() if now is None else now
                if value == 1:
                    dev["tp_touching"] = True
                    dev["tp_touch_time"] = ts
                    dev["tp_had_double"] = dev["tp_double"]
                    dev["tp_had_triple"] = dev["tp_triple"]
                    dev["tp_had_click"] = False
                    dev["tp_start_x"] = None
                    dev["tp_start_y"] = None
                    dev["tp_last_x"] = None
                    dev["tp_last_y"] = None
                    dev["tp_max_dist"] = 0
                    dev["tp_scroll_accum"] = 0
                elif value == 0:
                    if (
                        dev["tp_touching"]
                        and not dev["tp_had_click"]
                        and not dev["tp_had_triple"]
                        and (ts - dev["tp_touch_time"]) <= TAP_MAX_DURATION_S
                        and dev["tp_max_dist"] <= dev["tp_tap_max_move"]
                    ):
                        emit_name("right_down" if dev["tp_had_double"] else "left_down")
                    dev["tp_touching"] = False
                    dev["tp_scroll_accum"] = 0
                return
            if code == BTN_TOOL_DOUBLETAP:
                dev["tp_double"] = value == 1
                if value == 1:
                    dev["tp_had_double"] = True
                    dev["tp_last_y"] = None
                    dev["tp_scroll_accum"] = 0
                return
            if code == BTN_TOOL_TRIPLETAP:
                dev["tp_triple"] = value == 1
                if value == 1:
                    dev["tp_had_triple"] = True
                return
            if code in (BTN_LEFT, BTN_RIGHT, BTN_MIDDLE) and value == 1:
                dev["tp_had_click"] = True
        if value == 1 and code in BUTTON_DOWN_MAP:
            emit_name(BUTTON_DOWN_MAP[code])
        elif value == 0 and code in BUTTON_UP_MAP:
            emit_name(BUTTON_UP_MAP[code])
    elif ev_type == EV_REL:
        if code == REL_WHEEL and value != 0:
            emit_name("scroll_up" if value > 0 else "scroll_down")
        elif code == REL_HWHEEL and value != 0:
            emit_name("scroll_up" if value > 0 else "scroll_down")
        elif code == REL_WHEEL_HI_RES and not dev["has_rel_wheel"] and value != 0:
            dev["hi_res_accum"] += value
            if abs(dev["hi_res_accum"]) >= HI_RES_STEP:
                direction = "scroll_up" if dev["hi_res_accum"] > 0 else "scroll_down"
                dev["hi_res_accum"] = 0
                emit_name(direction)
        elif code == REL_HWHEEL_HI_RES and not dev["has_rel_wheel"] and value != 0:
            dev["hi_res_h_accum"] += value
            if abs(dev["hi_res_h_accum"]) >= HI_RES_STEP:
                direction = "scroll_up" if dev["hi_res_h_accum"] > 0 else "scroll_down"
                dev["hi_res_h_accum"] = 0
                emit_name(direction)
    elif ev_type == EV_ABS and dev.get("is_touchpad"):
        if code == ABS_X:
            if dev["tp_start_x"] is None:
                dev["tp_start_x"] = value
            dev["tp_last_x"] = value
            if dev["tp_start_x"] is not None:
                dev["tp_max_dist"] = max(dev["tp_max_dist"], abs(value - dev["tp_start_x"]))
        elif code == ABS_Y:
            if dev["tp_start_y"] is None:
                dev["tp_start_y"] = value
            prev_y = dev["tp_last_y"]
            dev["tp_last_y"] = value
            if dev["tp_start_y"] is not None:
                dev["tp_max_dist"] = max(dev["tp_max_dist"], abs(value - dev["tp_start_y"]))
            if dev["tp_double"] and not dev["tp_triple"] and prev_y is not None:
                dev["tp_scroll_accum"] += value - prev_y
                step = dev["tp_scroll_step"]
                if abs(dev["tp_scroll_accum"]) >= step:
                    direction = "scroll_up" if dev["tp_scroll_accum"] < 0 else "scroll_down"
                    dev["tp_scroll_accum"] = 0
                    emit_name(direction)


class RelayServer:
    def __init__(
        self,
        socket_path=DEFAULT_SOCKET,
        seat_uid_fn=read_active_seat_uid,
        probe_fn=probe_evdev_device,
        glob_fn=None,
    ):
        self.socket_path = socket_path
        self.seat_uid_fn = seat_uid_fn
        self.probe_fn = probe_fn
        self.glob_fn = glob_fn or (lambda: sorted(glob.glob("/dev/input/event*")))
        self.server_sock = None
        self.clients = {}
        self.devices = {}
        self.ignored_paths = set()
        self.device_names = []
        self.permission_denied = False
        self.active_uid = None
        self.last_seat_check = 0.0
        self.stopping = False

    def open_socket(self):
        parent = os.path.dirname(self.socket_path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, mode=0o755, exist_ok=True)
        try:
            os.unlink(self.socket_path)
        except FileNotFoundError:
            pass
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(self.socket_path)
        os.chmod(self.socket_path, 0o666)
        sock.listen(16)
        sock.setblocking(False)
        self.server_sock = sock

    def close(self):
        for fd in list(self.clients.keys()):
            self._drop_client(fd)
        for dev in list(self.devices.values()):
            try:
                os.close(dev["fd"])
            except OSError:
                pass
        self.devices.clear()
        if self.server_sock is not None:
            try:
                self.server_sock.close()
            except OSError:
                pass
            self.server_sock = None
        try:
            os.unlink(self.socket_path)
        except OSError:
            pass

    def _peer_uid(self, conn):
        raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEERCRED_STRUCT.size)
        _, uid, _ = PEERCRED_STRUCT.unpack(raw)
        return uid

    def _drop_client(self, fd):
        client = self.clients.pop(fd, None)
        if client is not None:
            try:
                client["sock"].close()
            except OSError:
                pass

    def _send_to(self, fd, payload):
        client = self.clients.get(fd)
        if client is None:
            return False
        try:
            sent = client["sock"].send(payload)
        except OSError:
            self._drop_client(fd)
            return False
        if sent != len(payload):
            self._drop_client(fd)
            return False
        return True

    def _refresh_active_uid(self, force=False):
        now = time.monotonic()
        if not force and now - self.last_seat_check < SEAT_POLL_S:
            return self.active_uid
        self.last_seat_check = now
        next_uid = self.seat_uid_fn()
        if next_uid != self.active_uid:
            self.active_uid = next_uid
            self._broadcast_devices()
        return self.active_uid

    def _device_payload_for(self, uid):
        if self.active_uid is not None and uid == self.active_uid:
            report = (len(self.device_names), tuple(self.device_names), self.permission_denied)
            body = {
                "evt": "devices",
                "count": len(self.device_names),
                "names": list(self.device_names),
                "permissionDenied": self.permission_denied,
            }
        else:
            report = (0, (), False)
            body = {
                "evt": "devices",
                "count": 0,
                "names": [],
                "permissionDenied": False,
            }
        return report, (json.dumps(body) + "\n").encode("utf-8")

    def _broadcast_devices(self):
        for fd in list(self.clients.keys()):
            client = self.clients.get(fd)
            if client is None:
                continue
            report, payload = self._device_payload_for(client["uid"])
            if report == client["last_report"]:
                continue
            if self._send_to(fd, payload):
                client["last_report"] = report

    def broadcast_pointer(self, name):
        active_uid = self._refresh_active_uid()
        if active_uid is None or not self.clients:
            return
        payload = (json.dumps({"evt": "pointer", "name": name}) + "\n").encode("utf-8")
        for fd in list(self.clients.keys()):
            client = self.clients.get(fd)
            if client is None or client["uid"] != active_uid:
                continue
            self._send_to(fd, payload)

    def accept_clients(self):
        while True:
            try:
                conn, _ = self.server_sock.accept()
            except BlockingIOError:
                return
            except OSError:
                return
            if len(self.clients) >= MAX_CLIENTS:
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            try:
                uid = self._peer_uid(conn)
                conn.setblocking(False)
            except OSError:
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            fd = conn.fileno()
            self.clients[fd] = {"sock": conn, "uid": uid, "last_report": None}
            self._refresh_active_uid(force=True)
            if fd in self.clients:
                report, payload = self._device_payload_for(uid)
                if self.clients[fd]["last_report"] != report and self._send_to(fd, payload):
                    self.clients[fd]["last_report"] = report

    def scan_devices(self):
        paths = self.glob_fn()
        existing = set(self.devices.keys())
        current_paths = set(paths)

        for removed in existing - current_paths:
            dev = self.devices.pop(removed)
            try:
                os.close(dev["fd"])
            except OSError:
                pass
        self.ignored_paths.intersection_update(current_paths)

        any_denied = False
        for path in paths:
            if path in self.devices or path in self.ignored_paths:
                continue
            dev, denied = self.probe_fn(path)
            if denied:
                any_denied = True
            elif dev is not None:
                self.devices[path] = dev
            else:
                self.ignored_paths.add(path)

        self.device_names = sorted(d["name"] for d in self.devices.values())
        self.permission_denied = any_denied and len(self.devices) == 0
        self._broadcast_devices()

    def step(self, timeout=0.25):
        event_size = INPUT_EVENT_STRUCT.size
        dev_fd_map = {dev["fd"]: dev for dev in self.devices.values()}
        watch_fds = [self.server_sock.fileno()] + list(self.clients.keys()) + list(dev_fd_map.keys())
        try:
            readable, _, _ = select.select(watch_fds, [], [], timeout)
        except (OSError, ValueError):
            self.scan_devices()
            return

        server_fd = self.server_sock.fileno()
        rescan_needed = False
        for fd in readable:
            if fd == server_fd:
                self.accept_clients()
            elif fd in self.clients:
                client = self.clients.get(fd)
                if client is None:
                    continue
                try:
                    data = client["sock"].recv(256)
                except BlockingIOError:
                    continue
                except OSError:
                    self._drop_client(fd)
                    continue
                if not data or len(data) >= 256:
                    self._drop_client(fd)
            elif fd in dev_fd_map:
                dev = dev_fd_map[fd]
                try:
                    raw = os.read(fd, event_size * 256)
                except BlockingIOError:
                    continue
                except OSError:
                    self.devices.pop(dev["path"], None)
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    rescan_needed = True
                    continue
                if not raw:
                    continue
                offset = 0
                limit = len(raw) - (len(raw) % event_size)
                is_tp = dev.get("is_touchpad")
                while offset < limit:
                    _, _, ev_type, code, value = INPUT_EVENT_STRUCT.unpack_from(raw, offset)
                    offset += event_size
                    if ev_type == 0:
                        continue
                    if ev_type == EV_REL and code < REL_HWHEEL:
                        continue
                    if ev_type == EV_ABS and (not is_tp or code > ABS_Y):
                        continue
                    handle_pointer_event(dev, ev_type, code, value, self.broadcast_pointer)
        if rescan_needed:
            self.scan_devices()

    def run(self):
        self.open_socket()
        next_scan = 0.0
        try:
            while not self.stopping:
                now = time.monotonic()
                if now >= next_scan:
                    self.scan_devices()
                    next_scan = now + RESCAN_S
                self._refresh_active_uid()
                self.step(0.25)
        finally:
            self.close()


def main():
    socket_path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SOCKET
    server = RelayServer(socket_path=socket_path)

    def stop_handler(_signum, _frame):
        server.stopping = True

    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)
    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
