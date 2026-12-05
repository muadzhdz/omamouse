#!/usr/bin/env python3
import errno
import fcntl
import glob
import hashlib
import json
import os
import re
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time

DEFAULT_SOCKET = "/run/omamouse/events.sock"
DEFAULT_LOCK_SOCKET = "/run/omamouse-lock/status.sock"
DEFAULT_SEAT = "seat0"
SEATS_DIR = "/run/systemd/seats"
SESSIONS_DIR = "/run/systemd/sessions"
UDEV_DATA_DIR = "/run/udev/data"
GRANTS_DIR = "/run/omamouse-grants"
DEV_INPUT_PREFIX = "/dev/input/event"
OMAMOUSE_ACL_ENTRY = "group:omamouse:r--"
RESCAN_S = 2.0
SEAT_POLL_S = 0.05
LOCK_FRESHNESS_S = 1.0
MAX_BROKER_LINE = 1024
MAX_CLIENTS = 4
MAX_ACCEPTS_PER_STEP = 16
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
GRAPHICAL_TYPES = frozenset(("wayland", "x11"))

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


def _default_getfacl(dev_path):
    try:
        proc = subprocess.run(
            ["/usr/bin/getfacl", "-cp", "--", dev_path],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", "replace")


def _default_setfacl(args):
    try:
        proc = subprocess.run(
            ["/usr/bin/setfacl"] + list(args),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def _extract_omamouse_acl(acl_text):
    if not isinstance(acl_text, str):
        return None
    for line in acl_text.splitlines():
        if line.startswith("group:omamouse:"):
            return line.split("\t", 1)[0].strip()
    return None


def _acl_digest(acl_text):
    return hashlib.sha256(acl_text.encode("utf-8", "replace")).hexdigest()


def _build_grant_record(st, acl_text):
    return {
        "dev_id": "%d:%d" % (os.major(st.st_rdev), os.minor(st.st_rdev)),
        "st_dev": int(st.st_dev),
        "st_ino": int(st.st_ino),
        "ctime_ns": int(st.st_ctime_ns),
        "acl_entry": _extract_omamouse_acl(acl_text),
        "acl_sha256": _acl_digest(acl_text),
    }


def _grant_matches_record(rec, st, acl_text):
    if not isinstance(rec, dict) or acl_text is None:
        return False
    cur = _build_grant_record(st, acl_text)
    return (
        cur["acl_entry"] == OMAMOUSE_ACL_ENTRY
        and rec.get("acl_entry") == OMAMOUSE_ACL_ENTRY
        and rec.get("dev_id") == cur["dev_id"]
        and rec.get("st_dev") == cur["st_dev"]
        and rec.get("st_ino") == cur["st_ino"]
        and rec.get("ctime_ns") == cur["ctime_ns"]
        and rec.get("acl_sha256") == cur["acl_sha256"]
    )


def _read_grants_ledger(ledger_path):
    try:
        with open(ledger_path, "r", encoding="utf-8", errors="replace") as fp:
            raw = fp.read(131072)
    except OSError:
        return {}
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {k: v for k, v in parsed.items() if isinstance(k, str) and isinstance(v, dict)}


def _write_grants_ledger(grants_dir, ledger_path, entries):
    tmp_path = os.path.join(grants_dir, "devices.tmp")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o600)
    try:
        payload = (json.dumps(entries, sort_keys=True) + "\n").encode("utf-8")
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp_path, ledger_path)


def _valid_dev_path(dev_path, dev_prefix):
    if not isinstance(dev_path, str) or not dev_path.startswith(dev_prefix):
        return False
    if "\n" in dev_path or "\r" in dev_path or "\x00" in dev_path or " " in dev_path:
        return False
    return ".." not in dev_path.split("/")


def grant_device_acl(
    dev_path,
    grants_dir=GRANTS_DIR,
    dev_prefix=DEV_INPUT_PREFIX,
    stat_fn=os.lstat,
    getfacl_fn=None,
    setfacl_fn=None,
):
    if not _valid_dev_path(dev_path, dev_prefix):
        return False
    try:
        st = stat_fn(dev_path)
    except OSError:
        return False
    if not stat.S_ISCHR(st.st_mode):
        return False
    getfacl = getfacl_fn or _default_getfacl
    setfacl = setfacl_fn or _default_setfacl

    os.makedirs(grants_dir, mode=0o700, exist_ok=True)
    os.chmod(grants_dir, 0o700)
    lock_path = os.path.join(grants_dir, "lock")
    ledger_path = os.path.join(grants_dir, "devices")
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        entries = _read_grants_ledger(ledger_path)
        acl_text = getfacl(dev_path)
        if acl_text is None:
            return False
        existing = entries.get(dev_path)
        if _grant_matches_record(existing, st, acl_text):
            return True
        if _extract_omamouse_acl(acl_text) is not None:
            if dev_path in entries:
                del entries[dev_path]
                _write_grants_ledger(grants_dir, ledger_path, entries)
            return True
        if not setfacl(["-n", "-m", "g:omamouse:r", "--", dev_path]):
            return False
        try:
            post_st = stat_fn(dev_path)
        except OSError:
            return False
        post_acl = getfacl(dev_path)
        if (
            not stat.S_ISCHR(post_st.st_mode)
            or post_st.st_dev != st.st_dev
            or post_st.st_ino != st.st_ino
            or post_st.st_rdev != st.st_rdev
            or post_acl is None
            or _extract_omamouse_acl(post_acl) != OMAMOUSE_ACL_ENTRY
        ):
            if dev_path in entries:
                del entries[dev_path]
                _write_grants_ledger(grants_dir, ledger_path, entries)
            return False
        entries[dev_path] = _build_grant_record(post_st, post_acl)
        _write_grants_ledger(grants_dir, ledger_path, entries)
        return True
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)


def forget_device_acl(dev_path, grants_dir=GRANTS_DIR, dev_prefix=DEV_INPUT_PREFIX):
    if not _valid_dev_path(dev_path, dev_prefix):
        return False
    if not os.path.isdir(grants_dir):
        return True
    lock_path = os.path.join(grants_dir, "lock")
    ledger_path = os.path.join(grants_dir, "devices")
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        entries = _read_grants_ledger(ledger_path)
        if dev_path in entries:
            del entries[dev_path]
            if entries:
                _write_grants_ledger(grants_dir, ledger_path, entries)
            else:
                try:
                    os.unlink(ledger_path)
                except FileNotFoundError:
                    pass
        return True
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)


def revoke_granted_acls(
    grants_dir=GRANTS_DIR,
    dev_prefix=DEV_INPUT_PREFIX,
    stat_fn=os.lstat,
    getfacl_fn=None,
    setfacl_fn=None,
):
    if not os.path.isdir(grants_dir):
        return 0
    getfacl = getfacl_fn or _default_getfacl
    setfacl = setfacl_fn or _default_setfacl
    lock_path = os.path.join(grants_dir, "lock")
    ledger_path = os.path.join(grants_dir, "devices")
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    revoked = 0
    remaining = {}
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        entries = _read_grants_ledger(ledger_path)
        for dev_path, rec in entries.items():
            if not _valid_dev_path(dev_path, dev_prefix):
                continue
            try:
                st = stat_fn(dev_path)
            except OSError:
                continue
            if not stat.S_ISCHR(st.st_mode):
                continue
            acl_text = getfacl(dev_path)
            if not _grant_matches_record(rec, st, acl_text):
                continue
            if setfacl(["-n", "-x", "g:omamouse", "--", dev_path]):
                revoked += 1
            else:
                remaining[dev_path] = rec
        if remaining:
            _write_grants_ledger(grants_dir, ledger_path, remaining)
        else:
            try:
                os.unlink(ledger_path)
            except FileNotFoundError:
                pass
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)
    if not remaining:
        try:
            os.unlink(lock_path)
        except OSError:
            pass
        try:
            os.rmdir(grants_dir)
        except OSError:
            pass
    return revoked


def read_device_seat(major, minor, udev_data_dir=UDEV_DATA_DIR):
    data_path = os.path.join(udev_data_dir, "c%d:%d" % (major, minor))
    try:
        with open(data_path, "r", encoding="utf-8", errors="replace") as fp:
            raw = fp.read(8192)
    except OSError:
        return None
    for line in raw.splitlines():
        if line.startswith("E:ID_SEAT="):
            value = line.split("=", 1)[1].strip()
            return value or DEFAULT_SEAT
    return DEFAULT_SEAT


def probe_evdev_device(path, seat=DEFAULT_SEAT, udev_data_dir=UDEV_DATA_DIR):
    fd = -1
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        st = os.fstat(fd)
        major = os.major(st.st_rdev)
        minor = os.minor(st.st_rdev)
        dev_seat = read_device_seat(major, minor, udev_data_dir=udev_data_dir)
        if dev_seat != seat:
            os.close(fd)
            return None, False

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
            "dev_id": "%d:%d" % (major, minor),
            "seat": dev_seat,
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


def read_active_seat(seats_dir=SEATS_DIR, sessions_dir=SESSIONS_DIR, seat=DEFAULT_SEAT):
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
    if not os.path.isfile(session_path):
        return None
    sess_kv = parse_kv_file(session_path, limit=8192)
    if not sess_kv:
        return None
    if sess_kv.get("SEAT") and sess_kv.get("SEAT") != seat:
        return None
    if sess_kv.get("STATE") != "active":
        return None
    if sess_kv.get("REMOTE") and sess_kv.get("REMOTE") != "0":
        return None
    if sess_kv.get("TYPE") and sess_kv.get("TYPE") not in GRAPHICAL_TYPES:
        return None
    if sess_kv.get("UID") and sess_kv.get("UID") != str(uid):
        return None
    devices = frozenset(d for d in sess_kv.get("DEVICES", "").split() if d)
    return {
        "seat": seat,
        "session": session_id,
        "uid": uid,
        "devices": devices,
        "explicit_locked": sess_kv.get("LOCKED") == "1",
    }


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


class LockBrokerClient:
    def __init__(self, socket_path=DEFAULT_LOCK_SOCKET, on_update=None):
        self.socket_path = socket_path
        self.on_update = on_update
        self.lock = threading.Lock()
        self.state = None
        self.updated_at = 0.0
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="omamouse-lock-client", daemon=True)

    def _set_state(self, state, ts):
        with self.lock:
            changed = state != self.state
            self.state = state
            self.updated_at = ts
        if changed and self.on_update is not None:
            self.on_update()

    def get_state(self):
        with self.lock:
            return self.state, self.updated_at

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread.is_alive():
            self.thread.join(1.0)

    def _handle_line(self, raw_line):
        try:
            msg = json.loads(raw_line.decode("utf-8", "replace"))
        except (ValueError, TypeError):
            return
        if not isinstance(msg, dict) or msg.get("evt") != "seat":
            return
        state = {
            "session": str(msg.get("session", "")),
            "uid": msg.get("uid") if isinstance(msg.get("uid"), int) and not isinstance(msg.get("uid"), bool) else -1,
            "locked": msg.get("locked") is not False,
            "verified": msg.get("verified") is True,
        }
        self._set_state(state, time.monotonic())

    def _run(self):
        while not self.stop_event.is_set():
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(0.5)
            try:
                sock.connect(self.socket_path)
                sock.setblocking(False)
            except OSError:
                try:
                    sock.close()
                except OSError:
                    pass
                self._set_state(None, 0.0)
                self.stop_event.wait(0.25)
                continue
            buf = bytearray()
            try:
                while not self.stop_event.is_set():
                    try:
                        readable, _, _ = select.select([sock], [], [], 0.25)
                    except (OSError, ValueError):
                        break
                    if not readable:
                        continue
                    try:
                        chunk = sock.recv(4096)
                    except BlockingIOError:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf.extend(chunk)
                    while b"\n" in buf:
                        idx = buf.index(b"\n")
                        raw_line = bytes(buf[:idx])
                        del buf[: idx + 1]
                        if len(raw_line) <= MAX_BROKER_LINE:
                            self._handle_line(raw_line)
                    if len(buf) > MAX_BROKER_LINE:
                        buf.clear()
            finally:
                try:
                    sock.close()
                except OSError:
                    pass
                self._set_state(None, 0.0)
            if not self.stop_event.is_set():
                self.stop_event.wait(0.25)


class SeatMonitor:
    def __init__(
        self,
        seat_state_fn,
        broker_state_fn=None,
        poll_s=SEAT_POLL_S,
        freshness_s=LOCK_FRESHNESS_S,
        on_revoke=None,
    ):
        self.seat_state_fn = seat_state_fn
        self.broker_state_fn = broker_state_fn or (lambda: (None, 0.0))
        self.poll_s = poll_s
        self.freshness_s = freshness_s
        self.on_revoke = on_revoke
        self.lock = threading.Lock()
        self.state = None
        self.revocation_epoch = 0
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="omamouse-seat", daemon=True)

    def _publish(self, final_state, revoke=False):
        notify = False
        with self.lock:
            prev = self.state
            prev_session = prev.get("session") if prev else None
            next_session = final_state.get("session") if final_state else None
            prev_uid = prev.get("uid") if prev else None
            next_uid = final_state.get("uid") if final_state else None
            if (
                revoke
                or final_state is None
                or not final_state.get("devices")
                or not final_state.get("lock_verified")
                or final_state.get("locked")
                or next_session != prev_session
                or next_uid != prev_uid
            ):
                self.revocation_epoch += 1
                notify = True
            self.state = final_state
        if notify and self.on_revoke is not None:
            self.on_revoke()

    def refresh_once(self):
        pre = self.seat_state_fn()
        if pre is None or not pre.get("devices"):
            self._publish(None, revoke=True)
            return None

        if pre.get("explicit_locked"):
            final_state = dict(pre, locked=True, lock_verified=True, lock_expires_at=0.0)
            self._publish(final_state, revoke=True)
            return final_state

        b_state, b_ts = self.broker_state_fn()
        now = time.monotonic()
        broker_fresh = b_state is not None and b_ts > 0.0 and (now - b_ts) < self.freshness_s
        broker_matches = (
            broker_fresh
            and b_state.get("session") == pre.get("session")
            and b_state.get("uid") == pre.get("uid")
        )
        broker_unlocked = broker_matches and b_state.get("verified") is True and b_state.get("locked") is False
        broker_locked_verified = broker_matches and b_state.get("verified") is True and b_state.get("locked") is True

        post = self.seat_state_fn()
        if post is None or not post.get("devices"):
            self._publish(None, revoke=True)
            return None

        if post.get("explicit_locked"):
            final_state = dict(post, locked=True, lock_verified=True, lock_expires_at=0.0)
            self._publish(final_state, revoke=True)
            return final_state

        b_state2, b_ts2 = self.broker_state_fn()
        now2 = time.monotonic()
        post_broker_fresh = b_state2 is not None and b_ts2 > 0.0 and (now2 - b_ts2) < self.freshness_s
        post_broker_matches = (
            post_broker_fresh
            and b_state2.get("session") == post.get("session")
            and b_state2.get("uid") == post.get("uid")
        )
        post_broker_unlocked = (
            post_broker_matches
            and b_state2.get("verified") is True
            and b_state2.get("locked") is False
        )
        post_broker_locked_verified = (
            post_broker_matches
            and b_state2.get("verified") is True
            and b_state2.get("locked") is True
        )

        if (
            broker_unlocked
            and post_broker_unlocked
            and post.get("session") == pre.get("session")
            and post.get("uid") == pre.get("uid")
        ):
            final_state = dict(
                post,
                locked=False,
                lock_verified=True,
                lock_expires_at=b_ts2 + self.freshness_s,
            )
            self._publish(final_state, revoke=False)
            return final_state

        final_state = dict(
            post,
            locked=True,
            lock_verified=broker_locked_verified or post_broker_locked_verified,
            lock_expires_at=0.0,
        )
        self._publish(final_state, revoke=True)
        return final_state

    def wake(self):
        self.wake_event.set()

    def get_snapshot(self):
        with self.lock:
            return self.state, self.revocation_epoch

    def get_state(self):
        with self.lock:
            return self.state

    def set_state(self, state):
        self._publish(state)

    def start(self):
        self.refresh_once()
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.wake_event.set()
        if self.thread.is_alive():
            self.thread.join(1.0)

    def _run(self):
        while not self.stop_event.is_set():
            self.wake_event.wait(self.poll_s)
            self.wake_event.clear()
            if self.stop_event.is_set():
                break
            self.refresh_once()


class RelayServer:
    def __init__(
        self,
        socket_path=DEFAULT_SOCKET,
        seat=DEFAULT_SEAT,
        lock_socket_path=DEFAULT_LOCK_SOCKET,
        seat_state_fn=None,
        broker_state_fn=None,
        probe_fn=None,
        glob_fn=None,
        lock_freshness_s=LOCK_FRESHNESS_S,
    ):
        self.socket_path = socket_path
        self.seat = seat
        self.lock_socket_path = lock_socket_path
        self.lock_freshness_s = lock_freshness_s
        self.seat_state_fn = seat_state_fn or (lambda: read_active_seat(seat=self.seat))
        self.wake_r, self.wake_w = os.pipe()
        os.set_blocking(self.wake_r, False)
        os.set_blocking(self.wake_w, False)
        self.broker_client = None
        if broker_state_fn is None:
            self.broker_client = LockBrokerClient(
                socket_path=self.lock_socket_path,
                on_update=self._on_broker_update,
            )
            broker_state_fn = self.broker_client.get_state
        self.broker_state_fn = broker_state_fn
        self.seat_monitor = SeatMonitor(
            self.seat_state_fn,
            broker_state_fn=self.broker_state_fn,
            poll_s=SEAT_POLL_S,
            freshness_s=lock_freshness_s,
            on_revoke=self._wake,
        )
        self.probe_fn = probe_fn or (lambda p: probe_evdev_device(p, seat=self.seat))
        self.glob_fn = glob_fn or (lambda: sorted(glob.glob("/dev/input/event*")))
        self.server_sock = None
        self.clients = {}
        self.devices = {}
        self.ignored_paths = set()
        self.permission_denied = False
        self.seat_state = None
        self.seat_epoch = -1
        self._monitor_snapshot = None
        self.stopping = False

    def _on_broker_update(self):
        self.seat_monitor.wake()
        self._wake()

    def _wake(self):
        if self.wake_w < 0:
            return
        try:
            os.write(self.wake_w, b"x")
        except OSError:
            pass

    def _is_state_eligible(self, state, now=None):
        if (
            state is None
            or not state.get("devices")
            or state.get("lock_verified") is not True
            or state.get("locked")
        ):
            return False
        cur = time.monotonic() if now is None else now
        if cur >= state.get("lock_expires_at", 0.0):
            return False
        b_state, b_ts = self.broker_state_fn()
        if (
            b_state is None
            or b_ts <= 0.0
            or (cur - b_ts) >= self.lock_freshness_s
            or b_state.get("verified") is not True
            or b_state.get("locked") is not False
        ):
            return False
        return b_state.get("session") == state.get("session") and b_state.get("uid") == state.get("uid")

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
        for attr in ("wake_r", "wake_w"):
            fd = getattr(self, attr, -1)
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(self, attr, -1)
        try:
            os.unlink(self.socket_path)
        except OSError:
            pass

    def _peer_cred(self, conn):
        raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEERCRED_STRUCT.size)
        pid, uid, _ = PEERCRED_STRUCT.unpack(raw)
        return pid, uid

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

    def _evict_ineligible(self):
        eligible = self._is_state_eligible(self.seat_state)
        seat_uid = self.seat_state.get("uid") if eligible else None
        for fd in list(self.clients.keys()):
            client = self.clients.get(fd)
            if client is None:
                continue
            if not eligible or client["uid"] != seat_uid:
                self._drop_client(fd)

    def _sync_seat_state(self):
        state, epoch = self.seat_monitor.get_snapshot()
        snapshot = (epoch, state)
        eligible = self._is_state_eligible(state)
        if snapshot != self._monitor_snapshot:
            self._monitor_snapshot = snapshot
            self.seat_epoch = epoch
            self.seat_state = (
                state
                if eligible
                else (None if state is None else dict(state, locked=True, lock_verified=False, lock_expires_at=0.0))
            )
            self._evict_ineligible()
            self._broadcast_devices()
        elif not eligible and (self.clients or (self.seat_state is not None and not self.seat_state.get("locked"))):
            self.seat_state = (
                None if state is None else dict(state, locked=True, lock_verified=False, lock_expires_at=0.0)
            )
            self._evict_ineligible()
            self._broadcast_devices()
        return self.seat_state

    def _active_device_names(self):
        if not self._is_state_eligible(self.seat_state):
            return []
        allowed = self.seat_state.get("devices")
        if not allowed:
            return []
        names = []
        for dev in self.devices.values():
            if dev.get("seat") != self.seat:
                continue
            if dev.get("dev_id") not in allowed:
                continue
            names.append(dev["name"])
        return sorted(names)

    def _device_payload(self):
        names = self._active_device_names()
        denied = self.permission_denied and len(names) == 0
        report = (len(names), tuple(names), denied)
        body = {
            "evt": "devices",
            "count": len(names),
            "names": names,
            "permissionDenied": denied,
        }
        return report, (json.dumps(body) + "\n").encode("utf-8")

    def _broadcast_devices(self):
        if not self.clients:
            return
        report, payload = self._device_payload()
        for fd in list(self.clients.keys()):
            client = self.clients.get(fd)
            if client is None or client["last_report"] == report:
                continue
            if self._send_to(fd, payload):
                client["last_report"] = report

    def broadcast_pointer(self, name, dev_id=None):
        state = self._sync_seat_state()
        if not self._is_state_eligible(state) or not self.clients:
            return
        allowed = state.get("devices")
        if not allowed or dev_id is None or dev_id not in allowed:
            return
        payload = (json.dumps({"evt": "pointer", "name": name}) + "\n").encode("utf-8")
        for fd in list(self.clients.keys()):
            self._send_to(fd, payload)

    def accept_clients(self):
        state = self._sync_seat_state()
        eligible = self._is_state_eligible(state)
        for _ in range(MAX_ACCEPTS_PER_STEP):
            try:
                conn, _ = self.server_sock.accept()
            except BlockingIOError:
                return
            except OSError:
                return
            try:
                pid, uid = self._peer_cred(conn)
                conn.setblocking(False)
            except OSError:
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            if not eligible or uid != state.get("uid") or len(self.clients) >= MAX_CLIENTS:
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            fd = conn.fileno()
            self.clients[fd] = {
                "sock": conn,
                "pid": pid,
                "uid": uid,
                "last_report": None,
            }
            report, payload = self._device_payload()
            if self._send_to(fd, payload) and fd in self.clients:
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

        self.permission_denied = any_denied and len(self.devices) == 0
        self._broadcast_devices()

    def step(self, timeout=0.25):
        event_size = INPUT_EVENT_STRUCT.size
        dev_fd_map = {dev["fd"]: dev for dev in self.devices.values()}
        watch_fds = [self.server_sock.fileno()] + list(self.clients.keys()) + list(dev_fd_map.keys())
        if self.wake_r >= 0:
            watch_fds.append(self.wake_r)
        try:
            readable, _, _ = select.select(watch_fds, [], [], timeout)
        except (OSError, ValueError):
            self.scan_devices()
            return

        server_fd = self.server_sock.fileno()
        rescan_needed = False
        for fd in readable:
            if fd == self.wake_r:
                try:
                    os.read(self.wake_r, 64)
                except OSError:
                    pass
                self._sync_seat_state()
            elif fd == server_fd:
                self.accept_clients()
            elif fd in self.clients:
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
                dev_id = dev.get("dev_id")
                while offset < limit:
                    _, _, ev_type, code, value = INPUT_EVENT_STRUCT.unpack_from(raw, offset)
                    offset += event_size
                    if ev_type == 0:
                        continue
                    if ev_type == EV_REL and code < REL_HWHEEL:
                        continue
                    if ev_type == EV_ABS and (not is_tp or code > ABS_Y):
                        continue
                    handle_pointer_event(
                        dev,
                        ev_type,
                        code,
                        value,
                        lambda event_name, d=dev_id: self.broadcast_pointer(event_name, dev_id=d),
                    )
        if rescan_needed:
            self.scan_devices()

    def run(self):
        if self.broker_client is not None:
            self.broker_client.start()
        self.seat_monitor.start()
        self._sync_seat_state()
        self.open_socket()
        next_scan = 0.0
        try:
            while not self.stopping:
                now = time.monotonic()
                if now >= next_scan:
                    self.scan_devices()
                    next_scan = now + RESCAN_S
                state = self._sync_seat_state()
                wait_s = 0.25
                if self._is_state_eligible(state, now=now):
                    rem = state.get("lock_expires_at", 0.0) - now
                    wait_s = min(0.25, max(0.01, rem))
                self.step(wait_s)
                self._sync_seat_state()
        finally:
            self.seat_monitor.stop()
            if self.broker_client is not None:
                self.broker_client.stop()
            self.close()


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) >= 2 and args[0] == "--grant-acl":
        return 0 if grant_device_acl(args[1]) else 1
    if len(args) >= 2 and args[0] == "--forget-acl":
        return 0 if forget_device_acl(args[1]) else 1
    if len(args) >= 1 and args[0] == "--revoke-acls":
        revoke_granted_acls()
        return 0

    socket_path = args[0] if len(args) > 0 else DEFAULT_SOCKET
    server = RelayServer(socket_path=socket_path)

    def stop_handler(_signum, _frame):
        server.stopping = True

    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)
    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
