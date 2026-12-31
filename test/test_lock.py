import hashlib
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "system"))
import omamouse_lock


class LockBrokerTests(unittest.TestCase):
    def test_read_seat_session_validates_uid_type_remote_and_controller(self):
        with tempfile.TemporaryDirectory() as seats, tempfile.TemporaryDirectory() as sessions:
            with open(os.path.join(seats, "seat0"), "w", encoding="utf-8") as fp:
                fp.write("ACTIVE=1\nACTIVE_UID=1000\n")
            with open(os.path.join(sessions, "1"), "w", encoding="utf-8") as fp:
                fp.write(
                    "UID=1000\nSEAT=seat0\nSTATE=active\nREMOTE=0\nTYPE=wayland\n"
                    "CONTROLLER=:1.47\nDEVICES=13:64 13:65\n"
                )
            state = omamouse_lock.read_seat_session(seats, sessions)
            self.assertEqual(state["session"], "1")
            self.assertEqual(state["uid"], 1000)
            self.assertEqual(state["controller"], ":1.47")
            self.assertEqual(state["devices"], frozenset(("13:64", "13:65")))
            self.assertFalse(state["explicit_locked"])

            with open(os.path.join(sessions, "1"), "w", encoding="utf-8") as fp:
                fp.write(
                    "UID=1000\nSEAT=seat0\nSTATE=active\nREMOTE=0\nTYPE=wayland\n"
                    "LOCKED=1\nCONTROLLER=:1.47\nDEVICES=13:64\n"
                )
            locked = omamouse_lock.read_seat_session(seats, sessions)
            self.assertTrue(locked["explicit_locked"])

            with open(os.path.join(seats, "seat0"), "w", encoding="utf-8") as fp:
                fp.write("ACTIVE=1\nACTIVE_UID=0\n")
            self.assertIsNone(omamouse_lock.read_seat_session(seats, sessions))

            with open(os.path.join(seats, "seat0"), "w", encoding="utf-8") as fp:
                fp.write("ACTIVE=1\nACTIVE_UID=1000\n")
            with open(os.path.join(sessions, "1"), "w", encoding="utf-8") as fp:
                fp.write("UID=1000\nSEAT=seat0\nSTATE=active\nREMOTE=1\nTYPE=wayland\nDEVICES=13:64\n")
            self.assertIsNone(omamouse_lock.read_seat_session(seats, sessions))

    def test_parse_hyprland_monitors_locked_and_shell_lock_line(self):
        self.assertEqual(
            omamouse_lock.parse_hyprland_monitors_locked('[{"id":0,"solitaryBlockedBy":["WINDOWED"]}]'),
            "unlocked",
        )
        self.assertEqual(
            omamouse_lock.parse_hyprland_monitors_locked('[{"id":0,"solitaryBlockedBy":["LOCK","WINDOWED"]}]'),
            "locked",
        )
        self.assertEqual(
            omamouse_lock.parse_hyprland_monitors_locked('[{"id":0,"solitaryBlockedBy":["WORKSPACE"]}]'),
            "unknown",
        )
        self.assertEqual(omamouse_lock.parse_hyprland_monitors_locked("[]"), "unknown")
        self.assertEqual(omamouse_lock.parse_hyprland_monitors_locked("bad"), "unknown")

        self.assertEqual(
            omamouse_lock.parse_shell_lock_line("2026-12-05 10:00:00.000 DEBUG qml: omarchy lock 2026-12-05T03:00:00Z lock-requested"),
            "locked",
        )
        self.assertEqual(
            omamouse_lock.parse_shell_lock_line("2026-12-05 10:00:01.000 DEBUG qml: omarchy lock 2026-12-05T03:00:01Z unlocked"),
            "unlocked",
        )
        self.assertIsNone(omamouse_lock.parse_shell_lock_line("plain log line"))

    def test_probe_compositor_and_shell_verifies_peers_and_queries_sockets(self):
        with tempfile.TemporaryDirectory() as rt:
            cur_uid = os.getuid()
            hypr_dir = os.path.join(rt, "hypr", "sig1")
            os.makedirs(hypr_dir)
            with open(os.path.join(hypr_dir, "hyprland.lock"), "w", encoding="utf-8") as fp:
                fp.write("2336\nwayland-1\n")

            hypr_sock_path = os.path.join(hypr_dir, ".socket.sock")
            shell_id = hashlib.md5(b"/usr/share/omarchy/shell\nwayland-1").hexdigest()[:16]
            shell_sock_path = os.path.join(rt, "omarchy-shell-%s.sock" % shell_id)

            hypr_monitors_reply = [b'[{"id":0,"solitaryBlockedBy":["WINDOWED"]}]']
            hypr_layers_reply = [b'{"eDP-1":{"levels":{"2":[{"pid":2654,"namespace":"omarchy-bar"}]}}}']
            shell_reply = [b"OK\x1ffalse\x1e"]
            stop_evt = threading.Event()

            def serve_hypr(path):
                srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                srv.bind(path)
                srv.listen(4)
                srv.settimeout(0.05)
                try:
                    while not stop_evt.is_set():
                        try:
                            conn, _ = srv.accept()
                        except socket.timeout:
                            continue
                        with conn:
                            conn.settimeout(0.5)
                            try:
                                req = conn.recv(256)
                                if req == b"j/layers":
                                    conn.sendall(hypr_layers_reply[0])
                                else:
                                    conn.sendall(hypr_monitors_reply[0])
                            except OSError:
                                pass
                finally:
                    srv.close()

            def serve_shell(path):
                srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                srv.bind(path)
                srv.listen(4)
                srv.settimeout(0.05)
                try:
                    while not stop_evt.is_set():
                        try:
                            conn, _ = srv.accept()
                        except socket.timeout:
                            continue
                        with conn:
                            conn.settimeout(0.5)
                            try:
                                conn.recv(256)
                                conn.sendall(shell_reply[0])
                            except OSError:
                                pass
                finally:
                    srv.close()

            t1 = threading.Thread(target=serve_hypr, args=(hypr_sock_path,), daemon=True)
            t2 = threading.Thread(target=serve_shell, args=(shell_sock_path,), daemon=True)
            t1.start()
            t2.start()
            try:
                peer_map = {
                    hypr_sock_path: (2336, cur_uid),
                    shell_sock_path: (2654, cur_uid),
                }
                shell_valid = [True]

                def fake_peer(sock):
                    return peer_map[sock.getpeername()]

                def fake_hypr_ok(pid, uid):
                    return pid == 2336 and uid == cur_uid

                def fake_shell_ok(pid, uid, cpid, lpids):
                    return shell_valid[0] and pid == 2654 and uid == cur_uid and cpid == 2336 and pid in lpids

                status, qs_pid = omamouse_lock.probe_compositor_and_shell(
                    cur_uid,
                    2336,
                    runtime_dir=rt,
                    verify_hyprland_fn=fake_hypr_ok,
                    verify_shell_fn=fake_shell_ok,
                    verify_peer_fn=fake_peer,
                )
                self.assertEqual(status, "unlocked")
                self.assertEqual(qs_pid, 2654)

                shell_reply[0] = b"OK\x1ftrue\x1e"
                status, qs_pid = omamouse_lock.probe_compositor_and_shell(
                    cur_uid,
                    2336,
                    runtime_dir=rt,
                    verify_hyprland_fn=fake_hypr_ok,
                    verify_shell_fn=fake_shell_ok,
                    verify_peer_fn=fake_peer,
                )
                self.assertEqual(status, "locked")
                self.assertEqual(qs_pid, 2654)

                # A cloned lock plugin answers SKIP on the shell socket;
                # the qs ipc fallback decides, and only on SKIP.
                shell_reply[0] = b"SKIP\x1e"
                status, qs_pid = omamouse_lock.probe_compositor_and_shell(
                    cur_uid,
                    2336,
                    runtime_dir=rt,
                    verify_hyprland_fn=fake_hypr_ok,
                    verify_shell_fn=fake_shell_ok,
                    verify_peer_fn=fake_peer,
                    shell_ipc_fn=lambda: "unlocked",
                )
                self.assertEqual(status, "unlocked")
                self.assertEqual(qs_pid, 2654)

                status, qs_pid = omamouse_lock.probe_compositor_and_shell(
                    cur_uid,
                    2336,
                    runtime_dir=rt,
                    verify_hyprland_fn=fake_hypr_ok,
                    verify_shell_fn=fake_shell_ok,
                    verify_peer_fn=fake_peer,
                    shell_ipc_fn=lambda: "unknown",
                )
                self.assertEqual(status, "unknown")
                self.assertEqual(qs_pid, 2654)

                shell_reply[0] = b"OK\x1ffalse\x1e"
                hypr_monitors_reply[0] = b'[{"id":0,"solitaryBlockedBy":["LOCK"]}]'
                status, qs_pid = omamouse_lock.probe_compositor_and_shell(
                    cur_uid,
                    2336,
                    runtime_dir=rt,
                    verify_hyprland_fn=fake_hypr_ok,
                    verify_shell_fn=fake_shell_ok,
                    verify_peer_fn=fake_peer,
                )
                self.assertEqual(status, "locked")
                self.assertIsNone(qs_pid)

                hypr_monitors_reply[0] = b'[{"id":0,"solitaryBlockedBy":["WINDOWED"]}]'
                peer_map[hypr_sock_path] = (9999, cur_uid)
                status, _ = omamouse_lock.probe_compositor_and_shell(
                    cur_uid,
                    2336,
                    runtime_dir=rt,
                    verify_hyprland_fn=fake_hypr_ok,
                    verify_shell_fn=fake_shell_ok,
                    verify_peer_fn=fake_peer,
                )
                self.assertEqual(status, "unknown")

                peer_map[hypr_sock_path] = (2336, cur_uid)
                shell_valid[0] = False
                status, _ = omamouse_lock.probe_compositor_and_shell(
                    cur_uid,
                    2336,
                    runtime_dir=rt,
                    verify_hyprland_fn=fake_hypr_ok,
                    verify_shell_fn=fake_shell_ok,
                    verify_peer_fn=fake_peer,
                )
                self.assertEqual(status, "unknown")

                shell_valid[0] = True
                hypr_layers_reply[0] = b'{"eDP-1":{"levels":{"2":[{"pid":9999,"namespace":"omarchy-bar"}]}}}'
                status, _ = omamouse_lock.probe_compositor_and_shell(
                    cur_uid,
                    2336,
                    runtime_dir=rt,
                    verify_hyprland_fn=fake_hypr_ok,
                    verify_shell_fn=fake_shell_ok,
                    verify_peer_fn=fake_peer,
                )
                self.assertEqual(status, "unknown")
            finally:
                stop_evt.set()
                t1.join(1.0)
                t2.join(1.0)

    def test_shell_ipc_fallback_authenticates_peer_and_parses_reply(self):
        with tempfile.TemporaryDirectory() as rt:
            cur_uid = os.getuid()
            ipc_dir = os.path.join(rt, "quickshell", "by-id", "testinstance")
            os.makedirs(ipc_dir)
            os.makedirs(os.path.join(rt, "quickshell", "by-pid"))
            os.symlink(ipc_dir, os.path.join(rt, "quickshell", "by-pid", "2654"))
            ipc_path = os.path.join(ipc_dir, "ipc.sock")
            proc_root = os.path.join(rt, "proc")
            os.makedirs(os.path.join(proc_root, "2654"))
            with open(os.path.join(proc_root, "2654", "stat"), "w", encoding="utf-8") as fp:
                fp.write("2654 (quickshell) " + " ".join(["S"] + ["0"] * 18 + ["424242"]) + "\n")
            reply = [b"\x05\x00" + omamouse_lock._qstring_bytes("false")]
            requests = []
            stop_evt = threading.Event()

            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(ipc_path)
            srv.listen(4)
            srv.settimeout(0.05)

            def serve():
                try:
                    while not stop_evt.is_set():
                        try:
                            conn, _ = srv.accept()
                        except socket.timeout:
                            continue
                        with conn:
                            conn.settimeout(0.5)
                            try:
                                requests.append(conn.recv(256))
                                conn.sendall(reply[0])
                            except OSError:
                                pass
                finally:
                    srv.close()

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                status = omamouse_lock.shell_ipc_lock_status(
                    cur_uid, 2654, rt, peer_check=lambda sock: (2654, cur_uid), expected_starttime="424242", proc_root=proc_root
                )
                self.assertEqual(status, "unlocked")
                self.assertEqual(
                    requests[0],
                    b"\x03"
                    + omamouse_lock._qstring_bytes("lock")
                    + omamouse_lock._qstring_bytes("isLocked")
                    + (0).to_bytes(4, "big"),
                )

                reply[0] = b"\x05\x00" + omamouse_lock._qstring_bytes("true")
                status = omamouse_lock.shell_ipc_lock_status(
                    cur_uid, 2654, rt, peer_check=lambda sock: (2654, cur_uid), expected_starttime="424242", proc_root=proc_root
                )
                self.assertEqual(status, "locked")

                # A replaced socket answering from another process fails
                # closed and is never even sent the request.
                before = len(requests)
                status = omamouse_lock.shell_ipc_lock_status(
                    cur_uid, 2654, rt, peer_check=lambda sock: (9999, cur_uid), expected_starttime="424242", proc_root=proc_root
                )
                self.assertEqual(status, "unknown")
                self.assertEqual(len(requests), before)

                # Malformed replies fail closed.
                for bad in (
                    b"\x02",
                    b"\x05\x01" + omamouse_lock._qstring_bytes("false"),
                    b"\x05\x00" + omamouse_lock._qstring_bytes("maybe"),
                    b"\x05\x00" + omamouse_lock._qstring_bytes("false") + b"extra",
                ):
                    reply[0] = bad
                    status = omamouse_lock.shell_ipc_lock_status(
                        cur_uid, 2654, rt, peer_check=lambda sock: (2654, cur_uid), expected_starttime="424242", proc_root=proc_root
                    )
                    self.assertEqual(status, "unknown", bad)
                # Start-time mismatch (PID reuse) and missing start time
                # fail closed without sending the request.
                before = len(requests)
                for expected in ("999999", None):
                    status = omamouse_lock.shell_ipc_lock_status(
                        cur_uid, 2654, rt, peer_check=lambda sock: (2654, cur_uid),
                        expected_starttime=expected, proc_root=proc_root,
                    )
                    self.assertEqual(status, "unknown")
                self.assertEqual(len(requests), before)

                # A symlink escaping the quickshell instance directory
                # fails closed.
                os.remove(os.path.join(rt, "quickshell", "by-pid", "2654"))
                os.symlink(rt, os.path.join(rt, "quickshell", "by-pid", "2654"))
                status = omamouse_lock.shell_ipc_lock_status(
                    cur_uid, 2654, rt, peer_check=lambda sock: (2654, cur_uid),
                    expected_starttime="424242", proc_root=proc_root,
                )
                self.assertEqual(status, "unknown")
            finally:
                stop_evt.set()
                thread.join(1.0)

    def test_verify_installed_omarchy_shell_rejects_spoofed_binaries_configs_and_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            usr_bin = os.path.join(tmp, "usr", "bin")
            omarchy_root = os.path.join(tmp, "usr", "share", "omarchy")
            shell_dir = os.path.join(omarchy_root, "shell")
            omarchy_bin = os.path.join(omarchy_root, "bin")
            proc_root = os.path.join(tmp, "proc")
            fake_dir = os.path.join(tmp, "tmp_spoof")
            for d in (usr_bin, shell_dir, omarchy_bin, proc_root, fake_dir):
                os.makedirs(d, exist_ok=True)
                os.chmod(d, 0o755)

            hypr_bin = os.path.join(usr_bin, "Hyprland")
            qs_bin = os.path.join(usr_bin, "quickshell")
            bash_bin = os.path.join(usr_bin, "bash")
            fake_qs = os.path.join(fake_dir, "quickshell")
            shell_qml = os.path.join(shell_dir, "shell.qml")
            launcher = os.path.join(omarchy_bin, "omarchy-launch-shell")
            for f in (hypr_bin, qs_bin, bash_bin, fake_qs, shell_qml, launcher):
                with open(f, "w", encoding="utf-8") as fp:
                    fp.write("ok\n")
                os.chmod(f, 0o755)

            def make_proc(pid, exe_path, ppid, uid, cmdline, env_items, cgroup, tracer=0):
                pdir = os.path.join(proc_root, str(pid))
                os.makedirs(pdir, exist_ok=True)
                exe_link = os.path.join(pdir, "exe")
                if os.path.lexists(exe_link):
                    os.unlink(exe_link)
                os.symlink(exe_path, exe_link)
                with open(os.path.join(pdir, "status"), "w", encoding="utf-8") as fp:
                    fp.write(
                        f"Name:\tproc\nPPid:\t{ppid}\nTracerPid:\t{tracer}\n"
                        f"Uid:\t{uid}\t{uid}\t{uid}\t{uid}\n"
                    )
                with open(os.path.join(pdir, "cmdline"), "wb") as fp:
                    fp.write(b"\x00".join(a.encode("utf-8") for a in cmdline) + b"\x00")
                with open(os.path.join(pdir, "environ"), "wb") as fp:
                    fp.write(b"\x00".join(e.encode("utf-8") for e in env_items) + b"\x00")
                with open(os.path.join(pdir, "cgroup"), "w", encoding="utf-8") as fp:
                    fp.write("0::" + cgroup + "\n")

            cg = "/user.slice/user-1000.slice/user@1000.service/session.slice/wayland-wm@hyprland.desktop.service"
            env_ok = [f"OMARCHY_PATH={omarchy_root}", "WAYLAND_DISPLAY=wayland-1"]
            make_proc(2336, hypr_bin, 2310, 1000, ["Hyprland"], env_ok, cg)
            make_proc(2800, bash_bin, 2336, 1000, ["/bin/bash", launcher], env_ok, cg)
            make_proc(2900, qs_bin, 2800, 1000, ["quickshell", "-n", "-p", shell_dir], env_ok, cg)

            self.assertTrue(
                omamouse_lock.verify_installed_hyprland(
                    2336, 1000, proc_root=proc_root, hyprland_bin=hypr_bin, require_root_uid=False
                )
            )
            self.assertFalse(
                omamouse_lock.verify_installed_hyprland(
                    2336, 1000, proc_root=proc_root, hyprland_bin=hypr_bin, require_root_uid=True
                )
            )
            self.assertTrue(
                omamouse_lock.verify_installed_omarchy_shell(
                    2900,
                    1000,
                    2336,
                    frozenset((2900,)),
                    proc_root=proc_root,
                    omarchy_path=omarchy_root,
                    quickshell_bin=qs_bin,
                    bash_bin=bash_bin,
                    require_root_uid=False,
                )
            )

            make_proc(2901, fake_qs, 2800, 1000, ["quickshell", "-n", "-p", shell_dir], env_ok, cg)
            self.assertFalse(
                omamouse_lock.verify_installed_omarchy_shell(
                    2901,
                    1000,
                    2336,
                    frozenset((2901,)),
                    proc_root=proc_root,
                    omarchy_path=omarchy_root,
                    quickshell_bin=qs_bin,
                    bash_bin=bash_bin,
                    require_root_uid=False,
                )
            )

            make_proc(2902, qs_bin, 2800, 1000, ["quickshell", "-n", "-p", fake_dir], env_ok, cg)
            self.assertFalse(
                omamouse_lock.verify_installed_omarchy_shell(
                    2902,
                    1000,
                    2336,
                    frozenset((2902,)),
                    proc_root=proc_root,
                    omarchy_path=omarchy_root,
                    quickshell_bin=qs_bin,
                    bash_bin=bash_bin,
                    require_root_uid=False,
                )
            )

            make_proc(
                2903,
                qs_bin,
                2800,
                1000,
                ["quickshell", "-n", "-p", shell_dir],
                env_ok + ["LD_PRELOAD=/tmp/evil.so"],
                cg,
            )
            self.assertFalse(
                omamouse_lock.verify_installed_omarchy_shell(
                    2903,
                    1000,
                    2336,
                    frozenset((2903,)),
                    proc_root=proc_root,
                    omarchy_path=omarchy_root,
                    quickshell_bin=qs_bin,
                    bash_bin=bash_bin,
                    require_root_uid=False,
                )
            )

            make_proc(2904, qs_bin, 2800, 1000, ["quickshell", "-n", "-p", shell_dir], env_ok, cg, tracer=4242)
            self.assertFalse(
                omamouse_lock.verify_installed_omarchy_shell(
                    2904,
                    1000,
                    2336,
                    frozenset((2904,)),
                    proc_root=proc_root,
                    omarchy_path=omarchy_root,
                    quickshell_bin=qs_bin,
                    bash_bin=bash_bin,
                    require_root_uid=False,
                )
            )

            make_proc(2801, bash_bin, 1, 1000, ["/bin/bash", launcher], env_ok, cg)
            make_proc(2905, qs_bin, 2801, 1000, ["quickshell", "-n", "-p", shell_dir], env_ok, cg)
            self.assertFalse(
                omamouse_lock.verify_installed_omarchy_shell(
                    2905,
                    1000,
                    2336,
                    frozenset((2905,)),
                    proc_root=proc_root,
                    omarchy_path=omarchy_root,
                    quickshell_bin=qs_bin,
                    bash_bin=bash_bin,
                    require_root_uid=False,
                )
            )

            self.assertFalse(
                omamouse_lock.verify_installed_omarchy_shell(
                    2900,
                    1000,
                    2336,
                    frozenset(),
                    proc_root=proc_root,
                    omarchy_path=omarchy_root,
                    quickshell_bin=qs_bin,
                    bash_bin=bash_bin,
                    require_root_uid=False,
                )
            )

    def test_evaluate_once_fails_closed_on_empty_devices_locks_and_seat_switch(self):
        base = {
            "seat": "seat0",
            "session": "1",
            "uid": 1000,
            "devices": frozenset(("13:64",)),
            "controller": ":1.47",
            "explicit_locked": False,
        }
        calls = [0]

        def normal_seat():
            return dict(base)

        srv = omamouse_lock.LockBrokerServer(
            seat_fn=normal_seat,
            logind_lock_fn=lambda _: False,
            controller_pid_fn=lambda _: 2336,
            user_probe_fn=lambda uid, pid: ("unlocked", 2654),
            enable_log_watcher=False,
        )
        res = srv.evaluate_once()
        self.assertEqual(res, {"evt": "seat", "session": "1", "uid": 1000, "locked": False, "verified": True})

        srv_empty = omamouse_lock.LockBrokerServer(
            seat_fn=lambda: dict(base, devices=frozenset()),
            logind_lock_fn=lambda _: False,
            controller_pid_fn=lambda _: 2336,
            user_probe_fn=lambda uid, pid: ("unlocked", 2654),
            enable_log_watcher=False,
        )
        res_empty = srv_empty.evaluate_once()
        self.assertTrue(res_empty["locked"])
        self.assertFalse(res_empty["verified"])

        srv_exp = omamouse_lock.LockBrokerServer(
            seat_fn=lambda: dict(base, explicit_locked=True),
            logind_lock_fn=lambda _: False,
            controller_pid_fn=lambda _: 2336,
            user_probe_fn=lambda uid, pid: ("unlocked", 2654),
            enable_log_watcher=False,
        )
        res_exp = srv_exp.evaluate_once()
        self.assertTrue(res_exp["locked"])
        self.assertTrue(res_exp["verified"])

        def switch_seat():
            calls[0] += 1
            return dict(base, session="1" if calls[0] == 1 else "2")

        srv_switch = omamouse_lock.LockBrokerServer(
            seat_fn=switch_seat,
            logind_lock_fn=lambda _: False,
            controller_pid_fn=lambda _: 2336,
            user_probe_fn=lambda uid, pid: ("unlocked", 2654),
            enable_log_watcher=False,
        )
        res_switch = srv_switch.evaluate_once()
        self.assertTrue(res_switch["locked"])
        self.assertFalse(res_switch["verified"])

    def test_broker_server_peer_auth_broadcast_and_one_way_enforcement(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "status.sock")
            allow = [False]
            srv = omamouse_lock.LockBrokerServer(
                socket_path=sock_path,
                seat_fn=lambda: None,
                peer_uid_ok_fn=lambda uid: allow[0],
                enable_log_watcher=False,
            )
            srv.open_socket()
            bad = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            good = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                bad.connect(sock_path)
                bad.settimeout(0.3)
                srv.accept_clients()
                self.assertEqual(len(srv.clients), 0)
                self.assertEqual(bad.recv(256), b"")

                allow[0] = True
                good.connect(sock_path)
                good.settimeout(0.3)
                srv.accept_clients()
                self.assertEqual(len(srv.clients), 1)
                first = json.loads(good.recv(4096).decode("utf-8").strip())
                self.assertTrue(first["locked"])
                self.assertFalse(first["verified"])

                srv.broadcast_state({"evt": "seat", "session": "1", "uid": 1000, "locked": False, "verified": True})
                second = json.loads(good.recv(4096).decode("utf-8").strip())
                self.assertFalse(second["locked"])
                self.assertTrue(second["verified"])

                good.sendall(b"spoof\n")
                srv.step(0.05)
                self.assertEqual(len(srv.clients), 0)
                try:
                    self.assertEqual(good.recv(256), b"")
                except ConnectionResetError:
                    pass
            finally:
                bad.close()
                good.close()
                srv.close()

    def test_drop_all_caps_succeeds_and_verifies_zero_caps(self):
        pid = os.fork()
        if pid == 0:
            try:
                omamouse_lock._drop_all_caps()
                os._exit(0)
            except Exception:
                os._exit(1)
        _, status = os.waitpid(pid, 0)
        self.assertTrue(os.WIFEXITED(status))
        self.assertEqual(os.WEXITSTATUS(status), 0)

    def test_user_probe_worker_reuses_child_and_reaps_cleanly_without_zombies(self):
        worker = omamouse_lock.UserProbeWorker(
            drop_privs=False,
            probe_fn=lambda uid, cpid: ("unlocked", cpid + 1),
        )
        try:
            res1 = worker.probe(os.getuid(), 2336)
            first_pid = worker.pid
            self.assertEqual(res1, ("unlocked", 2337))
            self.assertGreater(first_pid, 1)
            for _ in range(10):
                self.assertEqual(worker.probe(os.getuid(), 2336), ("unlocked", 2337))
                self.assertEqual(worker.pid, first_pid)
        finally:
            worker.stop()
        self.assertEqual(worker.pid, -1)
        self.assertEqual(worker._unreaped, set())
        with self.assertRaises(ChildProcessError):
            os.waitpid(first_pid, os.WNOHANG)

    def test_oversized_proc_metadata_rejected_as_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = os.path.join(tmp, "2900")
            os.makedirs(pdir)
            with open(os.path.join(pdir, "cmdline"), "wb") as fp:
                fp.write(b"quickshell\x00-n\x00-p\x00/usr/share/omarchy/shell\x00" + b"A" * 9000 + b"\x00-c\x00/tmp/evil\x00")
            with open(os.path.join(pdir, "environ"), "wb") as fp:
                fp.write(b"WAYLAND_DISPLAY=wayland-1\x00" + b"PAD=" + b"B" * (omamouse_lock.MAX_PROC_BYTES + 16) + b"\x00LD_PRELOAD=/tmp/x.so\x00")
            with open(os.path.join(pdir, "small"), "wb") as fp:
                fp.write(b"ok")

            self.assertIsNone(omamouse_lock._read_proc_bytes(2900, "cmdline", proc_root=tmp, limit=8192))
            self.assertIsNone(omamouse_lock._read_proc_bytes(2900, "environ", proc_root=tmp))
            self.assertEqual(omamouse_lock._read_proc_bytes(2900, "small", proc_root=tmp, limit=8), b"ok")

            lock_file = os.path.join(tmp, "hyprland.lock")
            with open(lock_file, "w", encoding="utf-8") as fp:
                fp.write("2336\n" + "x" * 300)
            self.assertIsNone(omamouse_lock._read_small_regular(lock_file, limit=256))

    def test_log_watcher_rejects_fifo_nonblocking_and_never_replaces_unreaped_child(self):
        with tempfile.TemporaryDirectory() as rt:
            by_id = os.path.join(rt, "quickshell", "by-id", "inst1")
            by_pid = os.path.join(rt, "quickshell", "by-pid")
            os.makedirs(by_id)
            os.makedirs(by_pid)
            os.symlink(by_id, os.path.join(by_pid, "2900"))
            fifo_path = os.path.join(by_id, "log.log")
            os.mkfifo(fifo_path)

            t0 = time.monotonic()
            self.assertIsNone(omamouse_lock._open_confined_log_fd(rt, 2900))
            self.assertLess(time.monotonic() - t0, 0.5)

            watcher = omamouse_lock.UserLogWatcherProcess(drop_privs=False, runtime_dir=rt)
            try:
                watcher.ensure(os.getuid(), 2900)
                first_pid = watcher.pid
                self.assertGreater(first_pid, 1)
                deadline = time.monotonic() + 1.0
                exited = False
                while time.monotonic() < deadline:
                    try:
                        if os.waitpid(first_pid, os.WNOHANG)[0] == first_pid:
                            exited = True
                            break
                    except ChildProcessError:
                        exited = True
                        break
                    time.sleep(0.01)
                self.assertTrue(exited)
                watcher.pid = -1
            finally:
                watcher.stop()

            os.unlink(fifo_path)
            with open(fifo_path, "w", encoding="utf-8") as fp:
                fp.write("init\n")
            opened = omamouse_lock._open_confined_log_fd(rt, 2900)
            self.assertIsNotNone(opened)
            os.close(opened[0])

            sleeper = os.fork()
            if sleeper == 0:
                time.sleep(5)
                os._exit(0)
            try:
                watcher._unreaped.add(sleeper)
                watcher.ensure(os.getuid(), 2900)
                self.assertEqual(watcher.pid, -1)

                worker = omamouse_lock.UserProbeWorker(drop_privs=False, probe_fn=lambda u, c: ("unlocked", 2900))
                worker._unreaped.add(sleeper)
                self.assertEqual(worker.probe(os.getuid(), 2336), ("unknown", None))
                self.assertEqual(worker.pid, -1)
            finally:
                os.kill(sleeper, 9)
                os.waitpid(sleeper, 0)
                watcher._unreaped.clear()

    def test_log_watcher_stops_cleanly_during_continuous_log_growth_and_allows_replacement(self):
        with tempfile.TemporaryDirectory() as rt:
            by_id = os.path.join(rt, "quickshell", "by-id", "inst1")
            by_id2 = os.path.join(rt, "quickshell", "by-id", "inst2")
            by_pid = os.path.join(rt, "quickshell", "by-pid")
            os.makedirs(by_id)
            os.makedirs(by_id2)
            os.makedirs(by_pid)
            os.symlink(by_id, os.path.join(by_pid, "2900"))
            os.symlink(by_id2, os.path.join(by_pid, "2901"))
            log1 = os.path.join(by_id, "log.log")
            log2 = os.path.join(by_id2, "log.log")
            with open(log1, "w", encoding="utf-8") as fp:
                fp.write("init\n")
            with open(log2, "w", encoding="utf-8") as fp:
                fp.write("init\n")

            stop_writer = threading.Event()

            def spam_log():
                line = "2026-12-05 16:40:00.000 DEBUG qml: unrelated noise " + ("x" * 200) + "\n"
                with open(log1, "a", encoding="utf-8") as fp:
                    while not stop_writer.is_set():
                        fp.write(line * 64)
                        fp.flush()

            writer = threading.Thread(target=spam_log, daemon=True)
            watcher = omamouse_lock.UserLogWatcherProcess(drop_privs=False, runtime_dir=rt)
            writer.start()
            try:
                watcher.ensure(os.getuid(), 2900)
                old_pid = watcher.pid
                self.assertGreater(old_pid, 1)
                time.sleep(0.05)

                t0 = time.monotonic()
                watcher.ensure(os.getuid(), 2901)
                self.assertLess(time.monotonic() - t0, 0.5)
                self.assertEqual(watcher._unreaped, set())
                new_pid = watcher.pid
                self.assertGreater(new_pid, 1)
                self.assertNotEqual(new_pid, old_pid)
                with self.assertRaises(ChildProcessError):
                    os.waitpid(old_pid, os.WNOHANG)

                time.sleep(0.05)
                with open(log2, "a", encoding="utf-8") as fp:
                    fp.write("2026-12-05 16:40:05.000 DEBUG qml: omarchy lock 2026-12-05T09:40:05Z lock-requested\n")
                    fp.flush()
                deadline = time.monotonic() + 1.0
                events = []
                while time.monotonic() < deadline and not events:
                    events.extend(watcher.read_events())
                    time.sleep(0.01)
                self.assertIn("locked", events)
            finally:
                stop_writer.set()
                writer.join(1.0)
                watcher.stop()
            self.assertEqual(watcher._unreaped, set())


if __name__ == "__main__":
    unittest.main()
