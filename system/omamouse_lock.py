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
HYPRLAND_BIN = "/usr/bin/Hyprland"
QUICKSHELL_BIN = "/usr/bin/quickshell"
BASH_BIN = "/usr/bin/bash"
POLL_S = 0.25
PROBE_TIMEOUT_S = 0.5
MAX_CLIENTS = 4
MAX_MONITORS_BYTES = 262144
MAX_PROC_BYTES = 131072
MAX_SHELL_LOG_LINE = 8192

PEERCRED_STRUCT = struct.Struct("3i")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
BUS_NAME_RE = re.compile(r"^:[0-9]+\.[0-9]+$")
SHELL_LOCK_RE = re.compile(r"\bDEBUG qml: omarchy lock \S+ (.+)$")
GRAPHICAL_TYPES = frozenset(("wayland", "x11"))
FORBIDDEN_SHELL_ENV = frozenset((
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "LD_AUDIT",
    "LD_DEBUG_OUTPUT",
    "QML_IMPORT_PATH",
    "QML2_IMPORT_PATH",
    "QT_PLUGIN_PATH",
    "QT_QPA_PLATFORM_PLUGIN_PATH",
    "QS_CONFIG_PATH",
))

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
        buf = bytearray()
        while len(buf) <= limit:
            chunk = os.read(fd, min(4096, limit + 1 - len(buf)))
            if not chunk:
                break
            buf.extend(chunk)
        if len(buf) > limit:
            return None
        return buf.decode("utf-8", "replace")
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


def _is_root_owned_readonly(path, expect_dir=False, require_root_uid=True):
    try:
        real = os.path.realpath(path)
        st = os.stat(real)
    except OSError:
        return None
    if expect_dir:
        if not stat.S_ISDIR(st.st_mode):
            return None
    else:
        if not stat.S_ISREG(st.st_mode):
            return None
    if require_root_uid and st.st_uid != 0:
        return None
    if (st.st_mode & 0o022) != 0:
        return None
    return real, st


def _verify_installed_binary(pid, installed_path, proc_root=PROC_ROOT, require_root_uid=True):
    if not isinstance(pid, int) or pid <= 1:
        return False
    expected = _is_root_owned_readonly(installed_path, expect_dir=False, require_root_uid=require_root_uid)
    if expected is None:
        return False
    expected_real, expected_st = expected
    exe_link = os.path.join(proc_root, str(pid), "exe")
    try:
        target = os.readlink(exe_link)
        if target.endswith(" (deleted)") or os.path.realpath(target) != expected_real:
            return False
        exe_st = os.stat(exe_link)
    except OSError:
        return False
    return exe_st.st_dev == expected_st.st_dev and exe_st.st_ino == expected_st.st_ino


def _read_proc_bytes(pid, name, proc_root=PROC_ROOT, limit=MAX_PROC_BYTES):
    path = os.path.join(proc_root, str(pid), name)
    fd = -1
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        os.set_blocking(fd, True)
        buf = bytearray()
        while len(buf) <= limit:
            chunk = os.read(fd, min(16384, limit + 1 - len(buf)))
            if not chunk:
                break
            buf.extend(chunk)
        if len(buf) > limit:
            return None
        return bytes(buf)
    except OSError:
        return None
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _parse_proc_status(raw_bytes):
    if not raw_bytes:
        return None, -1, -1
    uid_vals = None
    ppid = -1
    tracer_pid = -1
    for line in raw_bytes.decode("utf-8", "replace").splitlines():
        if line.startswith("Uid:"):
            uid_vals = line.split()[1:5]
        elif line.startswith("PPid:"):
            parts = line.split()
            if len(parts) >= 2:
                try:
                    ppid = int(parts[1])
                except ValueError:
                    ppid = -1
        elif line.startswith("TracerPid:"):
            parts = line.split()
            if len(parts) >= 2:
                try:
                    tracer_pid = int(parts[1])
                except ValueError:
                    tracer_pid = -1
    return uid_vals, ppid, tracer_pid


def _verify_proc_uid_and_untraced(pid, uid, proc_root=PROC_ROOT):
    uid_vals, ppid, tracer_pid = _parse_proc_status(_read_proc_bytes(pid, "status", proc_root=proc_root, limit=8192))
    if not uid_vals or len(uid_vals) < 4 or any(v != str(uid) for v in uid_vals):
        return None
    if tracer_pid != 0 or ppid <= 0:
        return None
    return ppid


def parse_hyprland_omarchy_layer_pids(raw_text):
    try:
        layers = json.loads(raw_text)
    except (ValueError, TypeError):
        return frozenset()
    if not isinstance(layers, dict):
        return frozenset()
    pids = set()
    for mon_data in layers.values():
        if not isinstance(mon_data, dict):
            continue
        levels = mon_data.get("levels")
        if not isinstance(levels, dict):
            continue
        for items in levels.values():
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                ns = item.get("namespace")
                pid = item.get("pid")
                if isinstance(ns, str) and ns.startswith("omarchy-") and isinstance(pid, int) and not isinstance(pid, bool) and pid > 1:
                    pids.add(pid)
    return frozenset(pids)


def _query_hyprland_socket(hypr_sock, controller_pid, uid, command_bytes, peer_check):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(0.3)
    try:
        s.connect(hypr_sock)
        peer_pid, peer_uid = peer_check(s)
        if peer_pid != controller_pid or peer_uid != uid:
            return None
        s.sendall(command_bytes)
        buf = bytearray()
        while len(buf) <= MAX_MONITORS_BYTES:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)
        if len(buf) > MAX_MONITORS_BYTES:
            return None
        return buf.decode("utf-8", "replace")
    except OSError:
        return None
    finally:
        try:
            s.close()
        except OSError:
            pass


def verify_installed_hyprland(
    controller_pid,
    uid,
    proc_root=PROC_ROOT,
    hyprland_bin=HYPRLAND_BIN,
    require_root_uid=True,
):
    if not _verify_installed_binary(controller_pid, hyprland_bin, proc_root=proc_root, require_root_uid=require_root_uid):
        return False
    return _verify_proc_uid_and_untraced(controller_pid, uid, proc_root=proc_root) is not None


def verify_installed_omarchy_shell(
    qs_pid,
    uid,
    controller_pid,
    layer_pids,
    proc_root=PROC_ROOT,
    omarchy_path=OMARCHY_PATH,
    quickshell_bin=QUICKSHELL_BIN,
    bash_bin=BASH_BIN,
    require_root_uid=True,
):
    if not isinstance(qs_pid, int) or qs_pid <= 1 or qs_pid not in layer_pids:
        return False
    if not _verify_installed_binary(qs_pid, quickshell_bin, proc_root=proc_root, require_root_uid=require_root_uid):
        return False

    omarchy_info = _is_root_owned_readonly(omarchy_path, expect_dir=True, require_root_uid=require_root_uid)
    if omarchy_info is None:
        return False
    omarchy_real, _ = omarchy_info
    shell_info = _is_root_owned_readonly(os.path.join(omarchy_real, "shell"), expect_dir=True, require_root_uid=require_root_uid)
    if shell_info is None:
        return False
    shell_real, _ = shell_info
    if _is_root_owned_readonly(os.path.join(shell_real, "shell.qml"), expect_dir=False, require_root_uid=require_root_uid) is None:
        return False
    launcher_info = _is_root_owned_readonly(
        os.path.join(omarchy_real, "bin", "omarchy-launch-shell"),
        expect_dir=False,
        require_root_uid=require_root_uid,
    )
    if launcher_info is None:
        return False
    launcher_real, _ = launcher_info

    qs_ppid = _verify_proc_uid_and_untraced(qs_pid, uid, proc_root=proc_root)
    if qs_ppid is None or qs_ppid <= 1:
        return False

    raw_cmd = _read_proc_bytes(qs_pid, "cmdline", proc_root=proc_root, limit=8192)
    if not raw_cmd:
        return False
    argv = [a.decode("utf-8", "replace") for a in raw_cmd.split(b"\x00") if a]
    if len(argv) < 3:
        return False
    path_args = []
    idx = 1
    while idx < len(argv):
        arg = argv[idx]
        if arg in ("-c", "--config") or arg.startswith("--config="):
            return False
        if arg in ("-p", "--path"):
            if idx + 1 >= len(argv):
                return False
            path_args.append(argv[idx + 1])
            idx += 2
            continue
        if arg.startswith("--path="):
            path_args.append(arg.split("=", 1)[1])
            idx += 1
            continue
        idx += 1
    if not path_args or any(os.path.realpath(p) != shell_real for p in path_args):
        return False

    raw_env = _read_proc_bytes(qs_pid, "environ", proc_root=proc_root, limit=MAX_PROC_BYTES)
    if not raw_env:
        return False
    for entry in raw_env.split(b"\x00"):
        if not entry or b"=" not in entry:
            continue
        key_b, val_b = entry.split(b"=", 1)
        key = key_b.decode("utf-8", "replace")
        if key in FORBIDDEN_SHELL_ENV:
            return False
        if key == "OMARCHY_PATH":
            val = val_b.decode("utf-8", "replace")
            if os.path.realpath(val) != omarchy_real:
                return False

    hypr_cg = _read_proc_bytes(controller_pid, "cgroup", proc_root=proc_root, limit=4096)
    qs_cg = _read_proc_bytes(qs_pid, "cgroup", proc_root=proc_root, limit=4096)
    if not hypr_cg or not qs_cg or qs_cg.strip() != hypr_cg.strip():
        return False

    if not _verify_installed_binary(qs_ppid, bash_bin, proc_root=proc_root, require_root_uid=require_root_uid):
        return False
    parent_ppid = _verify_proc_uid_and_untraced(qs_ppid, uid, proc_root=proc_root)
    if parent_ppid != controller_pid:
        return False
    parent_cg = _read_proc_bytes(qs_ppid, "cgroup", proc_root=proc_root, limit=4096)
    if not parent_cg or parent_cg.strip() != hypr_cg.strip():
        return False
    parent_cmd = _read_proc_bytes(qs_ppid, "cmdline", proc_root=proc_root, limit=8192)
    if not parent_cmd:
        return False
    p_argv = [a.decode("utf-8", "replace") for a in parent_cmd.split(b"\x00") if a]
    if len(p_argv) < 2 or os.path.realpath(p_argv[1]) != launcher_real:
        return False
    return True


def _qstring_bytes(text):
    raw = text.encode("utf-16-be")
    return len(raw).to_bytes(4, "big") + raw


def _proc_starttime(pid, proc_root=PROC_ROOT):
    raw = _read_proc_bytes(pid, "stat", proc_root=proc_root, limit=4096)
    if not raw:
        return None
    try:
        rest = raw.decode("utf-8", "replace").rsplit(")", 1)[1].split()
        return rest[19]
    except (IndexError, ValueError):
        return None


def shell_ipc_lock_status(uid, qs_pid, runtime_dir, peer_check=None, expected_starttime=None, proc_root=PROC_ROOT):
    # Fallback for lock plugins cloned from omarchy.lock: their plain
    # IpcHandler is not registered on the shell socket, which replies SKIP,
    # but it does answer on quickshell's own IPC socket. Connect to that
    # socket by the verified shell PID and authenticate the peer with
    # SO_PEERCRED before sending anything, so a replaced socket file or
    # symlink in the user-writable runtime directory cannot spoof it.
    peer_check = peer_check or _peer_cred
    if expected_starttime is None or _proc_starttime(qs_pid, proc_root=proc_root) != expected_starttime:
        return "unknown"
    path = os.path.join(runtime_dir, "quickshell", "by-pid", str(qs_pid), "ipc.sock")
    try:
        real_path = os.path.realpath(path)
        quickshell_dir = os.path.realpath(os.path.join(runtime_dir, "quickshell"))
        if os.path.dirname(os.path.dirname(real_path)) != os.path.join(quickshell_dir, "by-id"):
            return "unknown"
        if os.path.basename(real_path) != "ipc.sock":
            return "unknown"
        sock_st = os.lstat(real_path)
        if not stat.S_ISSOCK(sock_st.st_mode) or sock_st.st_uid != uid:
            return "unknown"
    except OSError:
        return "unknown"
    deadline = time.monotonic() + 0.3
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(max(0.01, deadline - time.monotonic()))
        sock.connect(real_path)
        peer_pid, peer_uid = peer_check(sock)
        if peer_pid != qs_pid or peer_uid != uid:
            return "unknown"
        # QDataStream variant tag 3 (StringCallCommand), then target,
        # function, and an empty argument vector.
        sock.settimeout(max(0.01, deadline - time.monotonic()))
        sock.sendall(
            b"\x03" + _qstring_bytes("lock") + _qstring_bytes("isLocked") + (0).to_bytes(4, "big")
        )
        buf = bytearray()
        while len(buf) < 6:
            if time.monotonic() >= deadline:
                return "unknown"
            sock.settimeout(max(0.01, deadline - time.monotonic()))
            chunk = sock.recv(64)
            if not chunk:
                return "unknown"
            buf.extend(chunk)
        # StringCallResponse tag 5 (Completed), isVoid byte, QString value.
        if buf[0] != 5 or buf[1] != 0:
            return "unknown"
        value_len = int.from_bytes(buf[2:6], "big")
        if value_len not in (8, 10):
            return "unknown"
        while len(buf) < 6 + value_len:
            if time.monotonic() >= deadline:
                return "unknown"
            sock.settimeout(max(0.01, deadline - time.monotonic()))
            chunk = sock.recv(64)
            if not chunk:
                return "unknown"
            buf.extend(chunk)
        if len(buf) != 6 + value_len:
            return "unknown"
        try:
            value = bytes(buf[6:]).decode("utf-16-be", "strict")
        except UnicodeDecodeError:
            return "unknown"
        if _proc_starttime(qs_pid, proc_root=proc_root) != expected_starttime:
            return "unknown"
        if value == "true":
            return "locked"
        if value == "false":
            return "unlocked"
        return "unknown"
    except OSError:
        return "unknown"
    finally:
        try:
            sock.close()
        except OSError:
            pass


def probe_compositor_and_shell(
    uid,
    controller_pid,
    runtime_dir=None,
    proc_root=PROC_ROOT,
    omarchy_path=OMARCHY_PATH,
    verify_hyprland_fn=None,
    verify_shell_fn=None,
    verify_peer_fn=None,
    shell_ipc_fn=None,
):
    rt = runtime_dir or ("/run/user/%d" % uid)
    hypr_check = verify_hyprland_fn or (
        lambda p, u: verify_installed_hyprland(p, u, proc_root=proc_root)
    )
    shell_check = verify_shell_fn or (
        lambda p, u, cpid, lpids: verify_installed_omarchy_shell(
            p, u, cpid, lpids, proc_root=proc_root, omarchy_path=omarchy_path
        )
    )
    peer_check = verify_peer_fn or _peer_cred
    if not hypr_check(controller_pid, uid):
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

    monitors_raw = _query_hyprland_socket(hypr_sock, controller_pid, uid, b"j/monitors", peer_check)
    if monitors_raw is None:
        return "unknown", None
    comp_status = parse_hyprland_monitors_locked(monitors_raw)
    if comp_status != "unlocked":
        return comp_status, None

    layers_raw = _query_hyprland_socket(hypr_sock, controller_pid, uid, b"j/layers", peer_check)
    if layers_raw is None:
        return "unknown", None
    layer_pids = parse_hyprland_omarchy_layer_pids(layers_raw)
    if not layer_pids:
        return "unknown", None

    shell_id = hashlib.md5(("%s/shell\n%s" % (omarchy_path, wayland_display)).encode("utf-8")).hexdigest()[:16]
    shell_sock = os.path.join(rt, "omarchy-shell-%s.sock" % shell_id)
    try:
        sock_st = os.lstat(shell_sock)
    except OSError:
        return "unknown", None
    if not stat.S_ISSOCK(sock_st.st_mode) or sock_st.st_uid != uid:
        return "unknown", None

    qs_pid = None
    s2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s2.settimeout(0.3)
    try:
        s2.connect(shell_sock)
        peer_pid, peer_uid = peer_check(s2)
        if peer_uid != uid or not shell_check(peer_pid, uid, controller_pid, layer_pids):
            return "unknown", None
        qs_pid = peer_pid
        qs_starttime = _proc_starttime(qs_pid, proc_root=proc_root)
        s2.sendall(b"lock\x1fisLocked\x1e")
        resp = s2.recv(256)
        if resp == b"OK\x1ftrue\x1e":
            return "locked", qs_pid
        if resp == b"OK\x1ffalse\x1e":
            return "unlocked", qs_pid
        if resp == b"SKIP\x1e":
            fallback = shell_ipc_fn or (
                lambda: shell_ipc_lock_status(uid, qs_pid, rt, peer_check=peer_check, expected_starttime=qs_starttime, proc_root=proc_root)
            )
            status = fallback()
            return (status if status in ("locked", "unlocked") else "unknown"), qs_pid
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


def _close_inherited_fds(keep_fds):
    keep = set(keep_fds)
    try:
        open_fds = [int(name) for name in os.listdir("/proc/self/fd")]
    except OSError:
        open_fds = range(3, 1024)
    for fd in open_fds:
        if fd >= 3 and fd not in keep:
            try:
                os.close(fd)
            except OSError:
                pass


def _parse_probe_payload(raw_bytes):
    try:
        msg = json.loads(raw_bytes.decode("utf-8", "replace").strip())
        status = msg.get("status", "unknown")
        qs_pid = msg.get("qs_pid")
        if status not in ("locked", "unlocked", "unknown"):
            status = "unknown"
        if not isinstance(qs_pid, int) or isinstance(qs_pid, bool) or qs_pid <= 1:
            qs_pid = None
        return status, qs_pid
    except (ValueError, TypeError):
        return "unknown", None


def _run_user_probe_worker(uid, gid, req_r, resp_w, probe_fn=None):
    _close_inherited_fds((req_r, resp_w))
    _drop_privileges(uid, gid)
    fn = probe_fn or probe_compositor_and_shell
    buf = bytearray()
    while True:
        try:
            chunk = os.read(req_r, 1024)
        except OSError:
            return
        if not chunk:
            return
        buf.extend(chunk)
        while b"\n" in buf:
            idx = buf.index(b"\n")
            raw_line = bytes(buf[:idx]).strip()
            del buf[: idx + 1]
            try:
                controller_pid = int(raw_line.decode("utf-8", "replace"))
            except ValueError:
                controller_pid = -1
            status, qs_pid = "unknown", None
            if controller_pid > 1:
                signal.alarm(2)
                try:
                    status, qs_pid = fn(uid, controller_pid)
                except Exception:
                    status, qs_pid = "unknown", None
                finally:
                    signal.alarm(0)
            payload = (json.dumps({"status": status, "qs_pid": qs_pid}) + "\n").encode("utf-8")
            try:
                os.write(resp_w, payload)
            except OSError:
                return
        if len(buf) > 1024:
            buf.clear()


class UserProbeWorker:
    def __init__(self, drop_privs=True, probe_fn=None):
        self.drop_privs = drop_privs
        self.probe_fn = probe_fn or probe_compositor_and_shell
        self.uid = None
        self.pid = -1
        self.req_w = -1
        self.resp_r = -1
        self._unreaped = set()

    def _reap_unreaped(self):
        for pid in list(self._unreaped):
            try:
                done, _ = os.waitpid(pid, os.WNOHANG)
                if done == pid:
                    self._unreaped.discard(pid)
            except ChildProcessError:
                self._unreaped.discard(pid)
            except OSError:
                self._unreaped.discard(pid)

    def _ensure_worker(self, uid):
        self._reap_unreaped()
        if self.uid == uid and self.pid > 0 and self.req_w >= 0 and self.resp_r >= 0:
            try:
                done, _ = os.waitpid(self.pid, os.WNOHANG)
                if done == 0:
                    return True
                self.pid = -1
            except OSError:
                self.pid = -1
        self.stop()
        if self._unreaped:
            return False
        if self.drop_privs:
            try:
                gid = pwd.getpwuid(uid).pw_gid
            except KeyError:
                return False
        else:
            gid = os.getgid()
        req_r, req_w = os.pipe()
        resp_r, resp_w = os.pipe()
        os.set_blocking(resp_r, False)
        pid = os.fork()
        if pid == 0:
            try:
                if self.drop_privs:
                    _run_user_probe_worker(uid, gid, req_r, resp_w, probe_fn=self.probe_fn)
                else:
                    _close_inherited_fds((req_r, resp_w))
                    buf = bytearray()
                    while True:
                        chunk = os.read(req_r, 1024)
                        if not chunk:
                            break
                        buf.extend(chunk)
                        while b"\n" in buf:
                            idx = buf.index(b"\n")
                            cpid = int(bytes(buf[:idx]).decode("utf-8", "replace").strip())
                            del buf[: idx + 1]
                            status, qs_pid = self.probe_fn(uid, cpid)
                            os.write(resp_w, (json.dumps({"status": status, "qs_pid": qs_pid}) + "\n").encode("utf-8"))
            except Exception:
                pass
            finally:
                for fd in (req_r, resp_w):
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                os._exit(0)
        os.close(req_r)
        os.close(resp_w)
        self.uid = uid
        self.pid = pid
        self.req_w = req_w
        self.resp_r = resp_r
        return True

    def probe(self, uid, controller_pid):
        if uid <= 0 or controller_pid is None or controller_pid <= 1:
            self.stop()
            return "unknown", None
        if not self._ensure_worker(uid):
            return "unknown", None
        try:
            os.write(self.req_w, ("%d\n" % controller_pid).encode("utf-8"))
        except OSError:
            self.stop()
            return "unknown", None
        buf = bytearray()
        deadline = time.monotonic() + PROBE_TIMEOUT_S
        while time.monotonic() < deadline and len(buf) < 1024:
            rem = max(0.01, deadline - time.monotonic())
            try:
                readable, _, _ = select.select([self.resp_r], [], [], min(0.05, rem))
            except (OSError, ValueError):
                self.stop()
                return "unknown", None
            if not readable:
                continue
            try:
                chunk = os.read(self.resp_r, 1024)
            except BlockingIOError:
                continue
            except OSError:
                self.stop()
                return "unknown", None
            if not chunk:
                self.stop()
                return "unknown", None
            buf.extend(chunk)
            if b"\n" in buf:
                return _parse_probe_payload(bytes(buf[: buf.index(b"\n")]))
        self.stop()
        return "unknown", None

    def stop(self):
        for attr in ("req_w", "resp_r"):
            fd = getattr(self, attr, -1)
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(self, attr, -1)
        if self.pid > 0:
            pid = self.pid
            self.pid = -1
            deadline = time.monotonic() + 0.3
            reaped = False
            while time.monotonic() < deadline:
                try:
                    done, _ = os.waitpid(pid, os.WNOHANG)
                    if done == pid:
                        reaped = True
                        break
                except ChildProcessError:
                    reaped = True
                    break
                except OSError:
                    reaped = True
                    break
                time.sleep(0.005)
            if not reaped:
                self._unreaped.add(pid)
        self.uid = None
        self._reap_unreaped()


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
            _close_inherited_fds((w_fd,))
            signal.alarm(2)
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
    eof_seen = False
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
                eof_seen = True
                break
            buf.extend(chunk)
    finally:
        try:
            os.close(r_fd)
        except OSError:
            pass
        if pid > 0:
            wait_end = time.monotonic() + (0.3 if eof_seen else 0.05)
            while time.monotonic() < wait_end:
                try:
                    if os.waitpid(pid, os.WNOHANG)[0] == pid:
                        break
                except OSError:
                    break
                time.sleep(0.005)
    return _parse_probe_payload(bytes(buf))


def _open_confined_log_fd(rt_dir, qs_pid, expected_uid=None):
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    qs_root = os.path.realpath(os.path.join(rt_dir, "quickshell"))
    by_id_root = os.path.join(qs_root, "by-id")
    by_pid_root = os.path.join(qs_root, "by-pid")
    resolved_dir = os.path.realpath(os.path.join(by_pid_root, str(qs_pid)))
    parent_dir = os.path.dirname(resolved_dir)
    leaf_dir = os.path.basename(resolved_dir)
    if not leaf_dir or leaf_dir in (".", "..") or "/" in leaf_dir:
        return None
    if parent_dir == by_id_root:
        sub_root = "by-id"
    elif parent_dir == by_pid_root and leaf_dir == str(qs_pid):
        sub_root = "by-pid"
    else:
        return None

    qs_fd = -1
    sub_fd = -1
    inst_fd = -1
    log_fd = -1
    try:
        qs_fd = os.open(qs_root, dir_flags)
        sub_fd = os.open(sub_root, dir_flags, dir_fd=qs_fd)
        inst_fd = os.open(leaf_dir, dir_flags, dir_fd=sub_fd)
        log_fd = os.open("log.log", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=inst_fd)
        st = os.fstat(log_fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(log_fd)
            log_fd = -1
            return None
        if expected_uid is not None and st.st_uid != expected_uid:
            os.close(log_fd)
            log_fd = -1
            return None
        path = os.path.join(resolved_dir, "log.log")
        fd_out = log_fd
        log_fd = -1
        return fd_out, st.st_dev, st.st_ino, path
    except OSError:
        return None
    finally:
        for fd in (log_fd, inst_fd, sub_fd, qs_fd):
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass


def _stop_requested(stop_fd):
    try:
        readable, _, _ = select.select([stop_fd], [], [], 0)
        return stop_fd in readable
    except (OSError, ValueError):
        return True


def _run_user_log_watcher(uid, gid, qs_pid, out_fd, stop_fd, runtime_dir=None, drop_privs=True):
    _close_inherited_fds((out_fd, stop_fd))
    if drop_privs:
        _drop_privileges(uid, gid)
    if _stop_requested(stop_fd):
        return
    rt = runtime_dir or ("/run/user/%d" % uid)
    opened = _open_confined_log_fd(rt, qs_pid, expected_uid=uid if drop_privs else None)
    if opened is None:
        return
    fd, dev_id, ino, path = opened
    libc = ctypes.CDLL(None, use_errno=True)
    libc.inotify_init1.argtypes = [ctypes.c_int]
    libc.inotify_init1.restype = ctypes.c_int
    libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    libc.inotify_add_watch.restype = ctypes.c_int
    mask = IN_MODIFY | IN_ATTRIB | IN_DELETE_SELF | IN_MOVE_SELF
    try:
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
                watch = [stop_fd] + ([ifd] if ifd >= 0 else [])
                timeout = 0.5 if ifd >= 0 else 0.1
                readable, _, _ = select.select(watch, [], [], timeout)
                if stop_fd in readable:
                    return
                if ifd >= 0 and ifd in readable:
                    try:
                        os.read(ifd, 4096)
                    except OSError:
                        pass
                cur_st = os.lstat(path)
                if not stat.S_ISREG(cur_st.st_mode) or cur_st.st_dev != dev_id or cur_st.st_ino != ino:
                    return
                pos = os.lseek(fd, 0, os.SEEK_CUR)
                if cur_st.st_size < pos:
                    os.lseek(fd, 0, os.SEEK_SET)
                    buf.clear()
                while True:
                    if _stop_requested(stop_fd):
                        return
                    try:
                        chunk = os.read(fd, 65536)
                    except BlockingIOError:
                        break
                    if not chunk:
                        break
                    buf.extend(chunk)
                    while b"\n" in buf:
                        if _stop_requested(stop_fd):
                            return
                        idx = buf.index(b"\n")
                        raw_line = bytes(buf[:idx])
                        del buf[: idx + 1]
                        if len(raw_line) <= MAX_SHELL_LOG_LINE:
                            state = parse_shell_lock_line(raw_line.decode("utf-8", "replace"))
                            if state in ("locked", "unlocked"):
                                try:
                                    os.write(out_fd, (state + "\n").encode("ascii"))
                                except OSError:
                                    return
                    if len(buf) > MAX_SHELL_LOG_LINE:
                        buf.clear()
        finally:
            if ifd >= 0:
                os.close(ifd)
    finally:
        os.close(fd)


class UserLogWatcherProcess:
    def __init__(self, drop_privs=True, runtime_dir=None):
        self.drop_privs = drop_privs
        self.runtime_dir = runtime_dir
        self.key = None
        self.pid = -1
        self.r_fd = -1
        self.stop_w = -1
        self.buf = bytearray()
        self._unreaped = set()

    def _reap_unreaped(self):
        for pid in list(self._unreaped):
            try:
                done, _ = os.waitpid(pid, os.WNOHANG)
                if done == pid:
                    self._unreaped.discard(pid)
            except (ChildProcessError, OSError):
                self._unreaped.discard(pid)

    def ensure(self, uid, qs_pid):
        self._reap_unreaped()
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
        if target is None or self._unreaped:
            return
        if self.drop_privs:
            try:
                gid = pwd.getpwuid(uid).pw_gid
            except KeyError:
                return
        else:
            gid = os.getgid()
        r_fd, w_fd = os.pipe()
        stop_r, stop_w = os.pipe()
        os.set_blocking(r_fd, False)
        pid = os.fork()
        if pid == 0:
            try:
                _run_user_log_watcher(
                    uid,
                    gid,
                    qs_pid,
                    w_fd,
                    stop_r,
                    runtime_dir=self.runtime_dir,
                    drop_privs=self.drop_privs,
                )
            except Exception:
                pass
            finally:
                for fd in (w_fd, stop_r):
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                os._exit(0)
        os.close(w_fd)
        os.close(stop_r)
        self.key = target
        self.pid = pid
        self.r_fd = r_fd
        self.stop_w = stop_w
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
        for attr in ("stop_w", "r_fd"):
            fd = getattr(self, attr, -1)
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(self, attr, -1)
        if self.pid > 0:
            pid = self.pid
            self.pid = -1
            deadline = time.monotonic() + 0.3
            reaped = False
            while time.monotonic() < deadline:
                try:
                    done, _ = os.waitpid(pid, os.WNOHANG)
                    if done == pid:
                        reaped = True
                        break
                except (ChildProcessError, OSError):
                    reaped = True
                    break
                time.sleep(0.005)
            if not reaped:
                self._unreaped.add(pid)
        self.key = None
        self.buf = bytearray()
        self._reap_unreaped()


class LockBrokerServer:
    def __init__(
        self,
        socket_path=DEFAULT_SOCKET,
        seat=DEFAULT_SEAT,
        seat_fn=None,
        logind_lock_fn=check_logind_locked,
        controller_pid_fn=resolve_controller_pid,
        user_probe_fn=None,
        peer_uid_ok_fn=None,
        enable_log_watcher=True,
    ):
        self.socket_path = socket_path
        self.seat = seat
        self.seat_fn = seat_fn or (lambda: read_seat_session(seat=self.seat))
        self.logind_lock_fn = logind_lock_fn
        self.controller_pid_fn = controller_pid_fn
        self.probe_worker = UserProbeWorker() if user_probe_fn is None else None
        self.user_probe_fn = user_probe_fn or self.probe_worker.probe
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
        if self.probe_worker is not None:
            self.probe_worker.stop()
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
