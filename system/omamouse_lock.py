#!/usr/bin/env python3
import ctypes
import glob
import grp
import hashlib
import json
import os
import pwd
import re
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import time

DEFAULT_SOCKET = "/run/omamouse-lock/status.sock"
DEFAULT_SEAT = "seat0"
SEATS_DIR = "/run/systemd/seats"
SESSIONS_DIR = "/run/systemd/sessions"
PROC_ROOT = "/proc"
OMARCHY_PATH = "/usr/share/omarchy"
POLL_S = 0.25
PROBE_TIMEOUT_S = 0.5
MAX_CLIENTS = 4
MAX_MONITORS_BYTES = 262144
MAX_SHELL_LOG_LINE = 8192

PEERCRED_STRUCT = struct.Struct("3i")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
BUS_NAME_RE = re.compile(r"^:[0-9]+\.[0-9]+$")
SHELL_LOCK_RE = re.compile(r"\bDEBUG qml: omarchy lock \S+ (.+)$")
GRAPHICAL_TYPES = frozenset(("wayland", "x11"))

PR_SET_NO_NEW_PRIVS = 38
PR_CAP_AMBIENT = 47
PR_CAP_AMBIENT_CLEAR_ALL = 4
LINUX_CAPABILITY_VERSION_3 = 0x20080522
IN_NONBLOCK = 0x800
IN_CLOEXEC = 0x80000
IN_MODIFY = 0x00000002
IN_ATTRIB = 0x00000004
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800


def parse_kv_file(path, limit=8192):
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


def read_seat_session(seats_dir=SEATS_DIR, sessions_dir=SESSIONS_DIR, seat=DEFAULT_SEAT):
    seat_kv = parse_kv_file(os.path.join(seats_dir, seat), limit=4096)
    session_id = seat_kv.get("ACTIVE", "")
    uid_text = seat_kv.get("ACTIVE_UID", "")
    if not session_id or not uid_text or not SESSION_ID_RE.match(session_id):
        return None
    try:
        uid = int(uid_text)
    except ValueError:
        return None
    if uid <= 0:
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
        "controller": sess_kv.get("CONTROLLER", ""),
        "explicit_locked": sess_kv.get("LOCKED") == "1",
    }


class _CapHeader(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("pid", ctypes.c_int)]


class _CapData(ctypes.Structure):
    _fields_ = [("effective", ctypes.c_uint32), ("permitted", ctypes.c_uint32), ("inheritable", ctypes.c_uint32)]


def _drop_all_caps():
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL, 0, 0, 0) != 0:
        raise OSError("prctl PR_CAP_AMBIENT_CLEAR_ALL failed")
    hdr = _CapHeader(LINUX_CAPABILITY_VERSION_3, 0)
    data = (_CapData * 2)()
    if libc.capset(ctypes.byref(hdr), ctypes.byref(data)) != 0:
        raise OSError("capset zero failed")
    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError("prctl PR_SET_NO_NEW_PRIVS failed")
    with open("/proc/self/status", "r", encoding="utf-8", errors="replace") as fp:
        status_text = fp.read(8192)
    zero_hex = "0000000000000000"
    for prefix in ("CapEff:", "CapPrm:", "CapAmb:"):
        matched = False
        for line in status_text.splitlines():
            if line.startswith(prefix):
                if line.split(":", 1)[1].strip() != zero_hex:
                    raise OSError("capability drop verification failed")
                matched = True
                break
        if not matched:
            raise OSError("missing capability status field")


def check_logind_locked(session_id, run_fn=subprocess.run):
    if not session_id or not SESSION_ID_RE.match(session_id):
        return True
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "timeout": 0.4,
        "check": False,
    }
    if run_fn is subprocess.run:
        kwargs["preexec_fn"] = _drop_all_caps
    try:
        proc = run_fn(
            ["loginctl", "show-session", session_id, "-p", "LockedHint", "--value"],
            **kwargs,
        )
    except (OSError, subprocess.TimeoutExpired):
        return True
    if proc.returncode != 0:
        return True
    return proc.stdout.decode("utf-8", "replace").strip().lower() != "no"


def resolve_controller_pid(controller_name, run_fn=subprocess.run):
    if not controller_name or not BUS_NAME_RE.match(controller_name):
        return None
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "timeout": 0.4,
        "check": False,
    }
    if run_fn is subprocess.run:
        kwargs["preexec_fn"] = _drop_all_caps
    try:
        proc = run_fn(
            [
                "busctl",
                "--system",
                "call",
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "GetConnectionUnixProcessID",
                "s",
                controller_name,
            ],
            **kwargs,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    parts = proc.stdout.decode("utf-8", "replace").strip().split()
    if len(parts) != 2 or parts[0] != "u":
        return None
    try:
        pid = int(parts[1])
    except ValueError:
        return None
    return pid if pid > 1 else None


def parse_hyprland_monitors_locked(raw_text):
    try:
        monitors = json.loads(raw_text)
    except (ValueError, TypeError):
        return "unknown"
    if not isinstance(monitors, list) or not monitors:
        return "unknown"
    has_readable = False
    for mon in monitors:
        if not isinstance(mon, dict):
            continue
        blockers = mon.get("solitaryBlockedBy")
        if not isinstance(blockers, list):
            blockers = []
        if "LOCK" in blockers:
            return "locked"
        if "WORKSPACE" not in blockers:
            has_readable = True
    return "unlocked" if has_readable else "unknown"


def parse_shell_lock_line(line):
    match = SHELL_LOCK_RE.search(line)
    if not match:
        return None
    event = match.group(1).strip()
    if event.startswith(("lock-requested", "lock-pending:", "lock-stranded:", "session-locked=true", "secure=true")):
        return "locked"
    if event.startswith(("unlocked", "lock-denied:", "session-locked=false", "secure=false")):
        return "unlocked"
    return None


def _read_small_regular(path, limit=4096):
    fd = -1
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        os.set_blocking(fd, True)
        return os.read(fd, limit).decode("utf-8", "replace")
    except OSError:
        return None
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _peer_cred(sock):
    raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEERCRED_STRUCT.size)
    pid, uid, _ = PEERCRED_STRUCT.unpack(raw)
    return pid, uid


def _exe_matches(pid, expected_basenames, proc_root=PROC_ROOT):
    try:
        exe = os.readlink(os.path.join(proc_root, str(pid), "exe"))
    except OSError:
        return False
    return os.path.basename(exe) in expected_basenames


def probe_compositor_and_shell(
    uid,
    controller_pid,
    runtime_dir=None,
    proc_root=PROC_ROOT,
    omarchy_path=OMARCHY_PATH,
    verify_exe_fn=None,
    verify_peer_fn=None,
):
    rt = runtime_dir or ("/run/user/%d" % uid)
    exe_check = verify_exe_fn or (lambda p, names: _exe_matches(p, names, proc_root=proc_root))
    peer_check = verify_peer_fn or _peer_cred
    if not exe_check(controller_pid, ("Hyprland",)):
        return "unknown", None

    hypr_sock = None
    wayland_display = None
    for lock_file in sorted(glob.glob(os.path.join(rt, "hypr", "*", "hyprland.lock"))):
        text = _read_small_regular(lock_file, limit=256)
        if not text:
            continue
        lines = text.splitlines()
        if len(lines) >= 2 and lines[0].strip() == str(controller_pid):
            hypr_sock = os.path.join(os.path.dirname(lock_file), ".socket.sock")
            wayland_display = lines[1].strip()
            break
    if not hypr_sock or not wayland_display:
        return "unknown", None

    comp_status = "unknown"
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(0.3)
    try:
        s.connect(hypr_sock)
        peer_pid, peer_uid = peer_check(s)
        if peer_pid != controller_pid or peer_uid != uid:
            return "unknown", None
        s.sendall(b"j/monitors")
        buf = bytearray()
        while len(buf) < MAX_MONITORS_BYTES:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)
        comp_status = parse_hyprland_monitors_locked(buf.decode("utf-8", "replace"))
    except OSError:
        return "unknown", None
    finally:
        try:
            s.close()
        except OSError:
            pass

    if comp_status != "unlocked":
        return comp_status, None

    shell_id = hashlib.md5(("%s/shell\n%s" % (omarchy_path, wayland_display)).encode("utf-8")).hexdigest()[:16]
    shell_sock = os.path.join(rt, "omarchy-shell-%s.sock" % shell_id)
    qs_pid = None
    s2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s2.settimeout(0.3)
    try:
        s2.connect(shell_sock)
        peer_pid, peer_uid = peer_check(s2)
        if peer_uid != uid or not exe_check(peer_pid, ("quickshell",)):
            return "unknown", None
        qs_pid = peer_pid
        s2.sendall(b"lock\x1fisLocked\x1e")
        resp = s2.recv(256)
        if resp == b"OK\x1ftrue\x1e":
            return "locked", qs_pid
        if resp == b"OK\x1ffalse\x1e":
            return "unlocked", qs_pid
        return "unknown", qs_pid
    except OSError:
        return "unknown", None
    finally:
        try:
            s2.close()
        except OSError:
            pass


def _drop_privileges(uid, gid):
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    _drop_all_caps()
    if os.getuid() != uid or os.geteuid() != uid or os.getgid() != gid or os.getegid() != gid:
        raise OSError("privilege drop verification failed")


def probe_as_user(uid, controller_pid):
    if uid <= 0 or controller_pid is None or controller_pid <= 1:
        return "unknown", None
    try:
        pw = pwd.getpwuid(uid)
        gid = pw.pw_gid
    except KeyError:
        return "unknown", None

    r_fd, w_fd = os.pipe()
    os.set_blocking(r_fd, False)
    pid = os.fork()
    if pid == 0:
        try:
            os.close(r_fd)
            _drop_privileges(uid, gid)
            status, qs_pid = probe_compositor_and_shell(uid, controller_pid)
            payload = (json.dumps({"status": status, "qs_pid": qs_pid}) + "\n").encode("utf-8")
            os.write(w_fd, payload)
        except Exception:
            pass
        finally:
            try:
                os.close(w_fd)
            except OSError:
                pass
            os._exit(0)

    os.close(w_fd)
    buf = bytearray()
    deadline = time.monotonic() + PROBE_TIMEOUT_S
    try:
        while time.monotonic() < deadline and len(buf) < 1024:
            rem = max(0.01, deadline - time.monotonic())
            readable, _, _ = select.select([r_fd], [], [], min(0.05, rem))
            if not readable:
                if os.waitpid(pid, os.WNOHANG)[0] == pid:
                    pid = -1
                    break
                continue
            try:
                chunk = os.read(r_fd, 1024)
            except BlockingIOError:
                continue
            except OSError:
                break
            if not chunk:
                break
            buf.extend(chunk)
            if b"\n" in buf:
                break
    finally:
        try:
            os.close(r_fd)
        except OSError:
            pass
        if pid > 0:
            try:
                done, _ = os.waitpid(pid, os.WNOHANG)
                if done == 0:
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
            except OSError:
                pass

    try:
        msg = json.loads(buf.decode("utf-8", "replace").strip())
        status = msg.get("status", "unknown")
        qs_pid = msg.get("qs_pid")
        if status not in ("locked", "unlocked", "unknown"):
            status = "unknown"
        if not isinstance(qs_pid, int) or qs_pid <= 1:
            qs_pid = None
        return status, qs_pid
    except (ValueError, TypeError):
        return "unknown", None


def _run_user_log_watcher(uid, gid, qs_pid, out_fd):
    _drop_privileges(uid, gid)
    rt = "/run/user/%d" % uid
    qs_root = os.path.realpath(os.path.join(rt, "quickshell"))
    candidate = os.path.join(rt, "quickshell", "by-pid", str(qs_pid), "log.log")
    path = os.path.realpath(candidate)
    if os.path.commonpath([qs_root, path]) != qs_root:
        return
    libc = ctypes.CDLL(None, use_errno=True)
    libc.inotify_init1.argtypes = [ctypes.c_int]
    libc.inotify_init1.restype = ctypes.c_int
    libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    libc.inotify_add_watch.restype = ctypes.c_int
    mask = IN_MODIFY | IN_ATTRIB | IN_DELETE_SELF | IN_MOVE_SELF
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        ino = os.fstat(fd).st_ino
        os.lseek(fd, 0, os.SEEK_END)
        ifd = libc.inotify_init1(IN_NONBLOCK | IN_CLOEXEC)
        if ifd >= 0:
            wd = libc.inotify_add_watch(ifd, path.encode("utf-8", "surrogateescape"), mask)
            if wd < 0:
                os.close(ifd)
                ifd = -1
        buf = bytearray()
        try:
            while True:
                if ifd >= 0:
                    readable, _, _ = select.select([ifd], [], [], 0.5)
                    if ifd in readable:
                        try:
                            os.read(ifd, 4096)
                        except OSError:
                            pass
                else:
                    time.sleep(0.1)
                cur_st = os.stat(path)
                if cur_st.st_ino != ino:
                    return
                pos = os.lseek(fd, 0, os.SEEK_CUR)
                if cur_st.st_size < pos:
                    os.lseek(fd, 0, os.SEEK_SET)
                    buf.clear()
                while True:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    while b"\n" in buf:
                        idx = buf.index(b"\n")
                        raw_line = bytes(buf[:idx])
                        del buf[: idx + 1]
                        if len(raw_line) <= MAX_SHELL_LOG_LINE:
                            state = parse_shell_lock_line(raw_line.decode("utf-8", "replace"))
                            if state == "locked":
                                os.write(out_fd, b"locked\n")
                            elif state == "unlocked":
                                os.write(out_fd, b"unlocked\n")
                    if len(buf) > MAX_SHELL_LOG_LINE:
                        buf.clear()
        finally:
            if ifd >= 0:
                os.close(ifd)
    finally:
        os.close(fd)


class UserLogWatcherProcess:
    def __init__(self):
        self.key = None
        self.pid = -1
        self.r_fd = -1
        self.buf = bytearray()

    def ensure(self, uid, qs_pid):
        target = (uid, qs_pid) if (uid is not None and uid > 0 and qs_pid is not None and qs_pid > 1) else None
        if target == self.key and self.pid > 0:
            try:
                done, _ = os.waitpid(self.pid, os.WNOHANG)
                if done == 0:
                    return
                self.pid = -1
            except OSError:
                self.pid = -1
        self.stop()
        if target is None:
            return
        try:
            gid = pwd.getpwuid(uid).pw_gid
        except KeyError:
            return
        r_fd, w_fd = os.pipe()
        os.set_blocking(r_fd, False)
        pid = os.fork()
        if pid == 0:
            try:
                os.close(r_fd)
                _run_user_log_watcher(uid, gid, qs_pid, w_fd)
            except Exception:
                pass
            finally:
                try:
                    os.close(w_fd)
                except OSError:
                    pass
                os._exit(0)
        os.close(w_fd)
        self.key = target
        self.pid = pid
        self.r_fd = r_fd
        self.buf = bytearray()

    def read_events(self):
        if self.r_fd < 0:
            return []
        out = []
        try:
            chunk = os.read(self.r_fd, 4096)
        except BlockingIOError:
            return []
        except OSError:
            self.stop()
            return []
        if not chunk:
            self.stop()
            return []
        self.buf.extend(chunk)
        while b"\n" in self.buf:
            idx = self.buf.index(b"\n")
            line = bytes(self.buf[:idx]).decode("utf-8", "replace").strip()
            del self.buf[: idx + 1]
            if line in ("locked", "unlocked"):
                out.append(line)
        return out

    def stop(self):
        if self.r_fd >= 0:
            try:
                os.close(self.r_fd)
            except OSError:
                pass
            self.r_fd = -1
        if self.pid > 0:
            try:
                os.kill(self.pid, signal.SIGTERM)
                deadline = time.monotonic() + 0.2
                while time.monotonic() < deadline:
                    if os.waitpid(self.pid, os.WNOHANG)[0] == self.pid:
                        break
                    time.sleep(0.01)
                else:
                    os.kill(self.pid, signal.SIGKILL)
                    os.waitpid(self.pid, 0)
            except OSError:
                pass
            self.pid = -1
        self.key = None
        self.buf = bytearray()


class LockBrokerServer:
    def __init__(
        self,
        socket_path=DEFAULT_SOCKET,
        seat=DEFAULT_SEAT,
        seat_fn=None,
        logind_lock_fn=check_logind_locked,
        controller_pid_fn=resolve_controller_pid,
        user_probe_fn=probe_as_user,
        peer_uid_ok_fn=None,
        enable_log_watcher=True,
    ):
        self.socket_path = socket_path
        self.seat = seat
        self.seat_fn = seat_fn or (lambda: read_seat_session(seat=self.seat))
        self.logind_lock_fn = logind_lock_fn
        self.controller_pid_fn = controller_pid_fn
        self.user_probe_fn = user_probe_fn
        self.peer_uid_ok_fn = peer_uid_ok_fn or self._default_peer_uid_ok
        self.enable_log_watcher = enable_log_watcher
        self.watcher = UserLogWatcherProcess() if enable_log_watcher else None
        self.server_sock = None
        self.clients = {}
        self.current = {"evt": "seat", "session": "", "uid": -1, "locked": True, "verified": False}
        self.stopping = False

    def _default_peer_uid_ok(self, uid):
        if uid == 0:
            return True
        try:
            return uid == pwd.getpwnam("omamouse").pw_uid
        except KeyError:
            return False

    def open_socket(self):
        parent = os.path.dirname(self.socket_path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, mode=0o750, exist_ok=True)
        try:
            os.unlink(self.socket_path)
        except FileNotFoundError:
            pass
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(self.socket_path)
        if os.geteuid() == 0:
            try:
                gid = grp.getgrnam("omamouse").gr_gid
                os.chown(self.socket_path, 0, gid)
            except (KeyError, OSError):
                pass
        os.chmod(self.socket_path, 0o660)
        sock.listen(8)
        sock.setblocking(False)
        self.server_sock = sock

    def close(self):
        if self.watcher is not None:
            self.watcher.stop()
        for fd in list(self.clients.keys()):
            self._drop_client(fd)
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

    def _drop_client(self, fd):
        sock = self.clients.pop(fd, None)
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _send_to(self, fd, payload):
        sock = self.clients.get(fd)
        if sock is None:
            return False
        try:
            sent = sock.send(payload)
        except OSError:
            self._drop_client(fd)
            return False
        if sent != len(payload):
            self._drop_client(fd)
            return False
        return True

    def broadcast_state(self, state):
        self.current = state
        payload = (json.dumps(state) + "\n").encode("utf-8")
        for fd in list(self.clients.keys()):
            self._send_to(fd, payload)

    def evaluate_once(self):
        pre = self.seat_fn()
        if pre is None or not pre.get("devices"):
            if self.watcher is not None:
                self.watcher.ensure(None, None)
            return {"evt": "seat", "session": "", "uid": -1, "locked": True, "verified": False}

        session_id = pre["session"]
        uid = pre["uid"]
        if pre.get("explicit_locked"):
            return {"evt": "seat", "session": session_id, "uid": uid, "locked": True, "verified": True}

        if self.logind_lock_fn(session_id):
            return {"evt": "seat", "session": session_id, "uid": uid, "locked": True, "verified": True}

        controller_pid = self.controller_pid_fn(pre.get("controller", ""))
        if controller_pid is None:
            return {"evt": "seat", "session": session_id, "uid": uid, "locked": True, "verified": False}

        status, qs_pid = self.user_probe_fn(uid, controller_pid)
        if self.watcher is not None:
            self.watcher.ensure(uid, qs_pid)

        post = self.seat_fn()
        if (
            post is None
            or post.get("session") != session_id
            or post.get("uid") != uid
            or post.get("controller") != pre.get("controller")
            or not post.get("devices")
        ):
            return {"evt": "seat", "session": "", "uid": -1, "locked": True, "verified": False}

        if post.get("explicit_locked"):
            return {"evt": "seat", "session": session_id, "uid": uid, "locked": True, "verified": True}

        if status == "unlocked":
            return {"evt": "seat", "session": session_id, "uid": uid, "locked": False, "verified": True}
        if status == "locked":
            return {"evt": "seat", "session": session_id, "uid": uid, "locked": True, "verified": True}
        return {"evt": "seat", "session": session_id, "uid": uid, "locked": True, "verified": False}

    def accept_clients(self):
        while True:
            try:
                conn, _ = self.server_sock.accept()
            except BlockingIOError:
                return
            except OSError:
                return
            try:
                _, uid = _peer_cred(conn)
                conn.setblocking(False)
            except OSError:
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            if not self.peer_uid_ok_fn(uid) or len(self.clients) >= MAX_CLIENTS:
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            fd = conn.fileno()
            self.clients[fd] = conn
            self._send_to(fd, (json.dumps(self.current) + "\n").encode("utf-8"))

    def step(self, timeout=POLL_S):
        watch_fds = [self.server_sock.fileno()] + list(self.clients.keys())
        watcher_fd = self.watcher.r_fd if (self.watcher is not None and self.watcher.r_fd >= 0) else -1
        if watcher_fd >= 0:
            watch_fds.append(watcher_fd)
        try:
            readable, _, _ = select.select(watch_fds, [], [], timeout)
        except (OSError, ValueError):
            return
        server_fd = self.server_sock.fileno()
        for fd in readable:
            if fd == server_fd:
                self.accept_clients()
            elif fd == watcher_fd:
                events = self.watcher.read_events()
                if "locked" in events:
                    self.broadcast_state(
                        {
                            "evt": "seat",
                            "session": self.current.get("session", ""),
                            "uid": self.current.get("uid", -1),
                            "locked": True,
                            "verified": True,
                        }
                    )
                elif "unlocked" in events:
                    self.broadcast_state(self.evaluate_once())
            elif fd in self.clients:
                self._drop_client(fd)

    def run(self):
        self.open_socket()
        next_poll = 0.0
        try:
            while not self.stopping:
                now = time.monotonic()
                if now >= next_poll:
                    self.broadcast_state(self.evaluate_once())
                    next_poll = now + POLL_S
                self.step(min(0.05, max(0.01, next_poll - time.monotonic())))
        finally:
            self.close()


def main():
    socket_path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SOCKET
    server = LockBrokerServer(socket_path=socket_path)

    def stop_handler(_signum, _frame):
        server.stopping = True

    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)
    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
