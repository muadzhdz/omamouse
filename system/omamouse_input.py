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
import subprocess
import sys
import threading
import time

DEFAULT_SOCKET = "/run/omamouse/events.sock"
DEFAULT_SEAT = "seat0"
SEATS_DIR = "/run/systemd/seats"
SESSIONS_DIR = "/run/systemd/sessions"
UDEV_DATA_DIR = "/run/udev/data"
PROC_ROOT = "/proc"
RESCAN_S = 2.0
SEAT_POLL_S = 0.05
LOCK_POLL_S = 0.5
LEASE_TTL_S = 1.0
MAX_CLIENT_LINE = 128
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


def check_session_locked(session_id):
    if not session_id or not SESSION_ID_RE.match(session_id):
        return True
    try:
        proc = subprocess.run(
            ["loginctl", "show-session", session_id, "-p", "LockedHint", "--value"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=0.5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return True
    if proc.returncode != 0:
        return True
    return proc.stdout.decode("utf-8", "replace").strip().lower() != "no"


def read_active_seat(seats_dir=SEATS_DIR, sessions_dir=SESSIONS_DIR, seat=DEFAULT_SEAT, lock_check_fn=None):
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
    if sess_kv.get("LOCKED") == "1":
        locked = True
        lock_verified = True
    elif lock_check_fn is not None:
        locked = bool(lock_check_fn(session_id))
        lock_verified = True
    else:
        locked = True
        lock_verified = False
    return {
        "seat": seat,
        "session": session_id,
        "uid": uid,
        "devices": devices,
        "locked": locked,
        "lock_verified": lock_verified,
    }


def _read_small_text(path, limit=4096):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fp:
            return fp.read(limit)
    except OSError:
        return None


def _in_graphical_session_cgroup(cg_text, uid, session_id):
    if not cg_text:
        return False
    session_scope = "/session-%s.scope" % session_id
    session_slice = "/user.slice/user-%d.slice/user@%d.service/session.slice/" % (uid, uid)
    for line in cg_text.splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        cg_path = parts[2].strip()
        if cg_path == session_scope or cg_path.endswith(session_scope):
            return True
        if cg_path.startswith(session_slice):
            return True
    return False


def _parse_proc_status(status_text):
    uid_vals = None
    ppid = -1
    if not status_text:
        return None, -1
    for line in status_text.splitlines():
        if line.startswith("Uid:"):
            uid_vals = line.split()[1:3]
        elif line.startswith("PPid:"):
            parts = line.split()
            if len(parts) >= 2:
                try:
                    ppid = int(parts[1])
                except ValueError:
                    ppid = -1
    return uid_vals, ppid


def verify_peer_process(pid, uid, seat_state, proc_root=PROC_ROOT):
    if seat_state is None or not seat_state.get("lock_verified") or seat_state.get("locked"):
        return False
    if uid != seat_state.get("uid") or pid <= 0:
        return False
    session_id = seat_state.get("session", "")
    if not session_id:
        return False

    peer_dir = os.path.join(proc_root, str(pid))
    peer_cg = _read_small_text(os.path.join(peer_dir, "cgroup"))
    if not _in_graphical_session_cgroup(peer_cg, uid, session_id):
        return False

    peer_uids, ppid = _parse_proc_status(_read_small_text(os.path.join(peer_dir, "status")))
    if not peer_uids or any(v != str(uid) for v in peer_uids) or ppid <= 1:
        return False

    raw_cmd = _read_small_text(os.path.join(peer_dir, "cmdline"))
    if not raw_cmd:
        return False
    argv = [arg for arg in raw_cmd.split("\x00") if arg]
    if not any(arg.endswith("/engine.py") and "omamouse" in arg for arg in argv):
        return False

    parent_dir = os.path.join(proc_root, str(ppid))
    parent_comm = _read_small_text(os.path.join(parent_dir, "comm"), limit=128)
    if parent_comm is None or parent_comm.strip() != "quickshell":
        return False

    parent_uids, _ = _parse_proc_status(_read_small_text(os.path.join(parent_dir, "status")))
    if not parent_uids or any(v != str(uid) for v in parent_uids):
        return False

    parent_cg = _read_small_text(os.path.join(parent_dir, "cgroup"))
    if not _in_graphical_session_cgroup(parent_cg, uid, session_id):
        return False
    return True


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


class SeatMonitor:
    def __init__(self, seat_state_fn, poll_s=0.25, lock_poll_s=LOCK_POLL_S, on_revoke=None):
        self.seat_state_fn = seat_state_fn
        self.poll_s = poll_s
        self.lock_poll_s = lock_poll_s
        self.on_revoke = on_revoke
        self.lock = threading.Lock()
        self.state = None
        self.revocation_epoch = 0
        self.last_lock_check = 0.0
        self.cached_locked = True
        self.cached_lock_session = ""
        self.cached_lock_verified = False
        self.stop_event = threading.Event()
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

    def refresh_once(self, force_lock=False):
        now = time.monotonic()
        state = self.seat_state_fn(False)
        if state is None:
            self.cached_locked = True
            self.cached_lock_session = ""
            self.cached_lock_verified = False
            self._publish(None, revoke=True)
            return None

        session_id = state.get("session", "")
        if state.get("lock_verified") is True and state.get("locked") is True:
            self.last_lock_check = now
            self.cached_locked = True
            self.cached_lock_session = session_id
            self.cached_lock_verified = True
            final_state = dict(state, locked=True, lock_verified=True)
            self._publish(final_state, revoke=True)
            return final_state

        is_new_session = session_id != self.cached_lock_session or not self.cached_lock_verified
        need_lock = force_lock or is_new_session or (now - self.last_lock_check >= self.lock_poll_s)

        if is_new_session:
            blocked = dict(state, locked=True, lock_verified=False)
            self.cached_locked = True
            self.cached_lock_session = ""
            self.cached_lock_verified = False
            self._publish(blocked, revoke=True)

        if need_lock:
            checked = self.seat_state_fn(True)
            post = self.seat_state_fn(False)
            if (
                post is not None
                and post.get("lock_verified") is True
                and post.get("locked") is True
            ):
                self.last_lock_check = time.monotonic()
                self.cached_locked = True
                self.cached_lock_session = post.get("session", "")
                self.cached_lock_verified = True
                final_state = dict(post, locked=True, lock_verified=True)
                revoke = True
            elif (
                checked is not None
                and post is not None
                and checked.get("session", "") == session_id
                and post.get("session", "") == session_id
                and checked.get("uid") == state.get("uid")
                and post.get("uid") == checked.get("uid")
                and checked.get("lock_verified") is True
            ):
                self.last_lock_check = time.monotonic()
                self.cached_locked = bool(checked.get("locked"))
                self.cached_lock_session = session_id
                self.cached_lock_verified = True
                final_state = dict(post, locked=self.cached_locked, lock_verified=True)
                revoke = self.cached_locked
            else:
                self.cached_locked = True
                self.cached_lock_session = ""
                self.cached_lock_verified = False
                final_state = None if post is None else dict(post, locked=True, lock_verified=False)
                revoke = True
        else:
            final_state = dict(state, locked=self.cached_locked, lock_verified=True)
            revoke = self.cached_locked

        self._publish(final_state, revoke=revoke)
        return final_state

    def get_snapshot(self):
        with self.lock:
            return self.state, self.revocation_epoch

    def get_state(self):
        with self.lock:
            return self.state

    def set_state(self, state):
        self._publish(state)

    def start(self):
        self.refresh_once(force_lock=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread.is_alive():
            self.thread.join(1.0)

    def _run(self):
        while not self.stop_event.wait(self.poll_s):
            self.refresh_once(force_lock=False)


class RelayServer:
    def __init__(
        self,
        socket_path=DEFAULT_SOCKET,
        seat=DEFAULT_SEAT,
        seat_state_fn=None,
        lock_check_fn=check_session_locked,
        peer_auth_fn=verify_peer_process,
        probe_fn=None,
        glob_fn=None,
        lease_ttl_s=LEASE_TTL_S,
    ):
        self.socket_path = socket_path
        self.seat = seat
        self.lease_ttl_s = lease_ttl_s
        self.lock_check_fn = lock_check_fn
        self.seat_state_fn = seat_state_fn or (
            lambda check_lock: read_active_seat(
                seat=self.seat,
                lock_check_fn=self.lock_check_fn if check_lock else None,
            )
        )
        self.wake_r, self.wake_w = os.pipe()
        os.set_blocking(self.wake_r, False)
        os.set_blocking(self.wake_w, False)
        self.seat_monitor = SeatMonitor(
            self.seat_state_fn,
            poll_s=SEAT_POLL_S,
            lock_poll_s=LOCK_POLL_S,
            on_revoke=self._wake,
        )
        self.peer_auth_fn = peer_auth_fn
        self.probe_fn = probe_fn or (lambda p: probe_evdev_device(p, seat=self.seat))
        self.glob_fn = glob_fn or (lambda: sorted(glob.glob("/dev/input/event*")))
        self.server_sock = None
        self.clients = {}
        self.devices = {}
        self.ignored_paths = set()
        self.permission_denied = False
        self.seat_state = None
        self.seat_epoch = -1
        self.stopping = False

    def _wake(self):
        if self.wake_w < 0:
            return
        try:
            os.write(self.wake_w, b"x")
        except OSError:
            pass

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
        for fd in list(self.clients.keys()):
            client = self.clients.get(fd)
            if client is None:
                continue
            if not self.peer_auth_fn(client["pid"], client["uid"], self.seat_state):
                self._drop_client(fd)

    def _revoke_all_leases(self):
        for client in self.clients.values():
            client["lease_session"] = None
            client["lease_until"] = 0.0

    def _sync_seat_state(self):
        state, epoch = self.seat_monitor.get_snapshot()
        if epoch != self.seat_epoch or state != self.seat_state:
            prev_session = self.seat_state.get("session") if self.seat_state else None
            next_session = state.get("session") if state else None
            if (
                epoch != self.seat_epoch
                or state is None
                or not state.get("lock_verified")
                or state.get("locked")
                or next_session != prev_session
            ):
                self._revoke_all_leases()
            self.seat_epoch = epoch
            self.seat_state = state
            self._evict_ineligible()
            self._broadcast_devices()
        return self.seat_state

    def _active_device_names(self):
        allowed = self.seat_state.get("devices") if self.seat_state else None
        names = []
        for dev in self.devices.values():
            if dev.get("seat") != self.seat:
                continue
            if allowed and dev.get("dev_id") not in allowed:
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

    def _handle_client_command(self, fd, line):
        client = self.clients.get(fd)
        if client is None:
            return
        try:
            msg = json.loads(line)
        except (ValueError, TypeError):
            self._drop_client(fd)
            return
        if not isinstance(msg, dict):
            self._drop_client(fd)
            return
        cmd = msg.get("cmd")
        seq = msg.get("seq")
        if seq is not None:
            if isinstance(seq, bool) or not isinstance(seq, int) or seq <= 0:
                self._drop_client(fd)
                return
            if seq <= client["last_seq"]:
                return
            client["last_seq"] = seq
        elif client["last_seq"] > 0:
            self._drop_client(fd)
            return
        if cmd == "revoke" or (cmd == "lease" and msg.get("unlocked") is not True):
            client["lease_session"] = None
            client["lease_until"] = 0.0
            if msg.get("lock") is True or msg.get("locked") is True:
                self._drop_client(fd)
            return
        if cmd == "lease" and msg.get("unlocked") is True:
            state = self._sync_seat_state()
            if (
                state is None
                or not state.get("lock_verified")
                or state.get("locked")
                or client["uid"] != state.get("uid")
                or not self.peer_auth_fn(client["pid"], client["uid"], state)
            ):
                client["lease_session"] = None
                client["lease_until"] = 0.0
                self._drop_client(fd)
                return
            client["lease_session"] = state.get("session")
            client["lease_until"] = time.monotonic() + self.lease_ttl_s
            return
        self._drop_client(fd)

    def broadcast_pointer(self, name, dev_id=None):
        state = self._sync_seat_state()
        if state is None or not state.get("lock_verified") or state.get("locked") or not self.clients:
            return
        allowed = state.get("devices")
        if dev_id is not None and allowed and dev_id not in allowed:
            return
        now = time.monotonic()
        session_id = state.get("session")
        payload = (json.dumps({"evt": "pointer", "name": name}) + "\n").encode("utf-8")
        for fd in list(self.clients.keys()):
            client = self.clients.get(fd)
            if client is None:
                continue
            if client["lease_session"] != session_id or now >= client["lease_until"]:
                client["lease_session"] = None
                client["lease_until"] = 0.0
                continue
            self._send_to(fd, payload)

    def accept_clients(self):
        state = self._sync_seat_state()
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
            if state is None or not state.get("lock_verified") or state.get("locked") or uid != state.get("uid"):
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            if not self.peer_auth_fn(pid, uid, state):
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            if len(self.clients) >= MAX_CLIENTS:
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
                "lease_session": None,
                "lease_until": 0.0,
                "last_seq": 0,
                "buf": bytearray(),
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
                if not data:
                    self._drop_client(fd)
                    continue
                buf = client["buf"]
                buf.extend(data)
                if len(buf) > MAX_CLIENT_LINE * 2:
                    self._drop_client(fd)
                    continue
                while b"\n" in buf and fd in self.clients:
                    idx = buf.index(b"\n")
                    raw_line = bytes(buf[:idx])
                    del buf[: idx + 1]
                    if len(raw_line) > MAX_CLIENT_LINE:
                        self._drop_client(fd)
                        break
                    self._handle_client_command(fd, raw_line.decode("utf-8", "replace"))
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
                self._sync_seat_state()
                self.step(0.25)
        finally:
            self.seat_monitor.stop()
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
