import hashlib
import json
import os
import socket
import sys
import tempfile
import threading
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
            hypr_dir = os.path.join(rt, "hypr", "sig1")
            os.makedirs(hypr_dir)
            with open(os.path.join(hypr_dir, "hyprland.lock"), "w", encoding="utf-8") as fp:
                fp.write("2336\nwayland-1\n")

            hypr_sock_path = os.path.join(hypr_dir, ".socket.sock")
            shell_id = hashlib.md5(b"/usr/share/omarchy/shell\nwayland-1").hexdigest()[:16]
            shell_sock_path = os.path.join(rt, "omarchy-shell-%s.sock" % shell_id)

            hypr_reply = [b'[{"id":0,"solitaryBlockedBy":["WINDOWED"]}]']
            shell_reply = [b"OK\x1ffalse\x1e"]
            stop_evt = threading.Event()

            def serve_one_shot(path, reply_box):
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
                                conn.sendall(reply_box[0])
                            except OSError:
                                pass
                finally:
                    srv.close()

            t1 = threading.Thread(target=serve_one_shot, args=(hypr_sock_path, hypr_reply), daemon=True)
            t2 = threading.Thread(target=serve_one_shot, args=(shell_sock_path, shell_reply), daemon=True)
            t1.start()
            t2.start()
            try:
                peer_map = {
                    hypr_sock_path: (2336, 1000),
                    shell_sock_path: (2654, 1000),
                }
                exe_map = {
                    2336: "Hyprland",
                    2654: "quickshell",
                }

                def fake_peer(sock):
                    return peer_map[sock.getpeername()]

                def fake_exe(pid, names):
                    return exe_map.get(pid) in names

                status, qs_pid = omamouse_lock.probe_compositor_and_shell(
                    1000,
                    2336,
                    runtime_dir=rt,
                    verify_exe_fn=fake_exe,
                    verify_peer_fn=fake_peer,
                )
                self.assertEqual(status, "unlocked")
                self.assertEqual(qs_pid, 2654)

                shell_reply[0] = b"OK\x1ftrue\x1e"
                status, qs_pid = omamouse_lock.probe_compositor_and_shell(
                    1000,
                    2336,
                    runtime_dir=rt,
                    verify_exe_fn=fake_exe,
                    verify_peer_fn=fake_peer,
                )
                self.assertEqual(status, "locked")
                self.assertEqual(qs_pid, 2654)

                shell_reply[0] = b"OK\x1ffalse\x1e"
                hypr_reply[0] = b'[{"id":0,"solitaryBlockedBy":["LOCK"]}]'
                status, qs_pid = omamouse_lock.probe_compositor_and_shell(
                    1000,
                    2336,
                    runtime_dir=rt,
                    verify_exe_fn=fake_exe,
                    verify_peer_fn=fake_peer,
                )
                self.assertEqual(status, "locked")
                self.assertIsNone(qs_pid)

                hypr_reply[0] = b'[{"id":0,"solitaryBlockedBy":["WINDOWED"]}]'
                peer_map[hypr_sock_path] = (9999, 1000)
                status, _ = omamouse_lock.probe_compositor_and_shell(
                    1000,
                    2336,
                    runtime_dir=rt,
                    verify_exe_fn=fake_exe,
                    verify_peer_fn=fake_peer,
                )
                self.assertEqual(status, "unknown")

                peer_map[hypr_sock_path] = (2336, 1000)
                exe_map[2654] = "python3"
                status, _ = omamouse_lock.probe_compositor_and_shell(
                    1000,
                    2336,
                    runtime_dir=rt,
                    verify_exe_fn=fake_exe,
                    verify_peer_fn=fake_peer,
                )
                self.assertEqual(status, "unknown")
            finally:
                stop_evt.set()
                t1.join(1.0)
                t2.join(1.0)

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


if __name__ == "__main__":
    unittest.main()
