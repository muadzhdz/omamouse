import hashlib
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "system"))
import omamouse_input


class RelayTests(unittest.TestCase):
    def _make_proc(self, root, pid, ppid, uid, cgroup, comm, cmdline):
        pdir = os.path.join(root, str(pid))
        os.makedirs(pdir, exist_ok=True)
        with open(os.path.join(pdir, "cgroup"), "w", encoding="utf-8") as fp:
            fp.write("0::" + cgroup + "\n")
        with open(os.path.join(pdir, "status"), "w", encoding="utf-8") as fp:
            fp.write(f"Name:\t{comm}\nPPid:\t{ppid}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        with open(os.path.join(pdir, "comm"), "w", encoding="utf-8") as fp:
            fp.write(comm + "\n")
        with open(os.path.join(pdir, "cmdline"), "w", encoding="utf-8") as fp:
            fp.write("\x00".join(cmdline) + "\x00")

    def test_evdev_event_mapping_handles_clicks_and_scroll(self):
        triggered = []
        dev_rel = {"has_rel_wheel": True, "hi_res_accum": 0, "hi_res_h_accum": 0}
        omamouse_input.handle_pointer_event(dev_rel, omamouse_input.EV_KEY, omamouse_input.BTN_LEFT, 1, triggered.append)
        omamouse_input.handle_pointer_event(dev_rel, omamouse_input.EV_KEY, omamouse_input.BTN_LEFT, 0, triggered.append)
        omamouse_input.handle_pointer_event(dev_rel, omamouse_input.EV_KEY, omamouse_input.BTN_RIGHT, 1, triggered.append)
        omamouse_input.handle_pointer_event(dev_rel, omamouse_input.EV_REL, omamouse_input.REL_WHEEL, 1, triggered.append)
        omamouse_input.handle_pointer_event(dev_rel, omamouse_input.EV_REL, omamouse_input.REL_WHEEL, -1, triggered.append)
        omamouse_input.handle_pointer_event(dev_rel, omamouse_input.EV_REL, omamouse_input.REL_WHEEL_HI_RES, 120, triggered.append)
        self.assertEqual(triggered, ["left_down", "left_up", "right_down", "scroll_up", "scroll_down"])

        triggered.clear()
        dev_hires = {"has_rel_wheel": False, "hi_res_accum": 0, "hi_res_h_accum": 0}
        omamouse_input.handle_pointer_event(dev_hires, omamouse_input.EV_REL, omamouse_input.REL_WHEEL_HI_RES, 60, triggered.append)
        omamouse_input.handle_pointer_event(dev_hires, omamouse_input.EV_REL, omamouse_input.REL_WHEEL_HI_RES, 60, triggered.append)
        omamouse_input.handle_pointer_event(dev_hires, omamouse_input.EV_REL, omamouse_input.REL_WHEEL_HI_RES, -120, triggered.append)
        self.assertEqual(triggered, ["scroll_up", "scroll_down"])

    def test_touchpad_two_finger_scroll_and_taps(self):
        triggered = []
        tp = {
            "is_touchpad": True,
            "has_rel_wheel": False,
            "hi_res_accum": 0,
            "hi_res_h_accum": 0,
            "tp_scroll_step": 40,
            "tp_tap_max_move": 30,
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
        }
        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_KEY, omamouse_input.BTN_TOUCH, 1, triggered.append, now=1.0)
        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_ABS, omamouse_input.ABS_X, 500, triggered.append, now=1.01)
        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_ABS, omamouse_input.ABS_Y, 500, triggered.append, now=1.01)
        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_KEY, omamouse_input.BTN_TOUCH, 0, triggered.append, now=1.08)

        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_KEY, omamouse_input.BTN_TOUCH, 1, triggered.append, now=2.0)
        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_KEY, omamouse_input.BTN_TOOL_DOUBLETAP, 1, triggered.append, now=2.01)
        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_KEY, omamouse_input.BTN_TOOL_DOUBLETAP, 0, triggered.append, now=2.06)
        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_KEY, omamouse_input.BTN_TOUCH, 0, triggered.append, now=2.07)

        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_KEY, omamouse_input.BTN_TOUCH, 1, triggered.append, now=3.0)
        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_KEY, omamouse_input.BTN_TOOL_DOUBLETAP, 1, triggered.append, now=3.01)
        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_ABS, omamouse_input.ABS_Y, 400, triggered.append, now=3.02)
        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_ABS, omamouse_input.ABS_Y, 350, triggered.append, now=3.05)
        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_ABS, omamouse_input.ABS_Y, 400, triggered.append, now=3.09)
        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_KEY, omamouse_input.BTN_TOOL_DOUBLETAP, 0, triggered.append, now=3.35)
        omamouse_input.handle_pointer_event(tp, omamouse_input.EV_KEY, omamouse_input.BTN_TOUCH, 0, triggered.append, now=3.36)

        self.assertEqual(triggered, ["left_down", "right_down", "scroll_up", "scroll_down"])

    def test_pointer_motion_does_not_trigger_audio(self):
        triggered = []
        dev = {"has_rel_wheel": True, "hi_res_accum": 0, "hi_res_h_accum": 0}
        omamouse_input.handle_pointer_event(dev, omamouse_input.EV_REL, 0, 15, triggered.append)
        omamouse_input.handle_pointer_event(dev, omamouse_input.EV_REL, 1, -20, triggered.append)
        self.assertEqual(triggered, [])

    def test_read_device_seat_defaults_to_seat0_and_detects_other_seats(self):
        with tempfile.TemporaryDirectory() as udev_dir:
            with open(os.path.join(udev_dir, "c13:73"), "w", encoding="utf-8") as fp:
                fp.write("E:ID_INPUT_MOUSE=1\n")
            with open(os.path.join(udev_dir, "c13:74"), "w", encoding="utf-8") as fp:
                fp.write("E:ID_INPUT_MOUSE=1\nE:ID_SEAT=seat1\n")
            self.assertEqual(omamouse_input.read_device_seat(13, 73, udev_dir), "seat0")
            self.assertEqual(omamouse_input.read_device_seat(13, 74, udev_dir), "seat1")
            self.assertIsNone(omamouse_input.read_device_seat(13, 99, udev_dir))

    def test_read_active_seat_validates_session_type_remote_and_lock(self):
        with tempfile.TemporaryDirectory() as seats, tempfile.TemporaryDirectory() as sessions:
            with open(os.path.join(seats, "seat0"), "w", encoding="utf-8") as fp:
                fp.write("ACTIVE=1\nACTIVE_UID=1000\n")
            with open(os.path.join(sessions, "1"), "w", encoding="utf-8") as fp:
                fp.write("UID=1000\nSEAT=seat0\nSTATE=active\nREMOTE=0\nTYPE=wayland\nDEVICES=13:73 13:74\n")
            state = omamouse_input.read_active_seat(seats, sessions, lock_check_fn=lambda _: False)
            self.assertEqual(state["uid"], 1000)
            self.assertEqual(state["session"], "1")
            self.assertEqual(state["devices"], frozenset(("13:73", "13:74")))
            self.assertFalse(state["locked"])
            self.assertTrue(state["lock_verified"])

            unverified = omamouse_input.read_active_seat(seats, sessions, lock_check_fn=None)
            self.assertTrue(unverified["locked"])
            self.assertFalse(unverified["lock_verified"])

            locked = omamouse_input.read_active_seat(seats, sessions, lock_check_fn=lambda _: True)
            self.assertTrue(locked["locked"])

            with open(os.path.join(sessions, "1"), "w", encoding="utf-8") as fp:
                fp.write("UID=1000\nSEAT=seat0\nSTATE=active\nREMOTE=1\nTYPE=wayland\n")
            self.assertIsNone(omamouse_input.read_active_seat(seats, sessions, lock_check_fn=lambda _: False))

            with open(os.path.join(sessions, "1"), "w", encoding="utf-8") as fp:
                fp.write("UID=1000\nSEAT=seat0\nSTATE=closing\nREMOTE=0\nTYPE=wayland\n")
            self.assertIsNone(omamouse_input.read_active_seat(seats, sessions, lock_check_fn=lambda _: False))

            with open(os.path.join(seats, "seat0"), "w", encoding="utf-8") as fp:
                fp.write("ACTIVE=../bad\nACTIVE_UID=1000\n")
            self.assertIsNone(omamouse_input.read_active_seat(seats, sessions, lock_check_fn=lambda _: False))

    def test_verify_peer_process_enforces_session_cgroup_parent_and_lock(self):
        with tempfile.TemporaryDirectory() as proc_root:
            session_cg = "/user.slice/user-1000.slice/user@1000.service/session.slice/wayland-wm@hyprland.desktop.service"
            self._make_proc(proc_root, 200, 1, 1000, session_cg, "quickshell", ["quickshell", "-n"])
            self._make_proc(
                proc_root,
                201,
                200,
                1000,
                session_cg,
                "python3",
                ["/usr/bin/python3", "-I", "-u", "/home/u/.config/omarchy/plugins/io.github.muadzhdz.omamouse/engine.py"],
            )
            self._make_proc(
                proc_root,
                202,
                200,
                1000,
                "/user.slice/user-1000.slice/user@1000.service/app.slice/bg.service",
                "python3",
                ["/usr/bin/python3", "/home/u/.config/omarchy/plugins/io.github.muadzhdz.omamouse/engine.py"],
            )
            self._make_proc(proc_root, 203, 1, 1000, session_cg, "bash", ["bash"])
            self._make_proc(
                proc_root,
                204,
                203,
                1000,
                session_cg,
                "python3",
                ["/usr/bin/python3", "/home/u/.config/omarchy/plugins/io.github.muadzhdz.omamouse/engine.py"],
            )

            seat_open = {"seat": "seat0", "session": "1", "uid": 1000, "devices": frozenset(("13:73",)), "locked": False, "lock_verified": True}
            seat_unverified = dict(seat_open, lock_verified=False)
            seat_locked = dict(seat_open, locked=True)

            self.assertTrue(omamouse_input.verify_peer_process(201, 1000, seat_open, proc_root=proc_root))
            self.assertFalse(omamouse_input.verify_peer_process(201, 1000, seat_unverified, proc_root=proc_root))
            self.assertFalse(omamouse_input.verify_peer_process(201, 1000, seat_locked, proc_root=proc_root))
            self.assertFalse(omamouse_input.verify_peer_process(202, 1000, seat_open, proc_root=proc_root))
            self.assertFalse(omamouse_input.verify_peer_process(204, 1000, seat_open, proc_root=proc_root))
            self.assertFalse(omamouse_input.verify_peer_process(201, 1001, seat_open, proc_root=proc_root))

    def test_relay_server_rejects_ineligible_without_sync_refresh_and_evicts_on_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "events.sock")
            current_uid = os.getuid()
            seat_box = [{
                "seat": "seat0",
                "session": "1",
                "uid": current_uid + 1,
                "devices": frozenset(("13:73",)),
                "locked": False,
                "lock_verified": True,
            }]
            refresh_calls = [0]
            auth_calls = [0]
            allow_peer = [False]

            def count_seat(check_lock):
                refresh_calls[0] += 1
                base = dict(seat_box[0])
                if not check_lock:
                    base["locked"] = True
                    base["lock_verified"] = False
                return base

            def count_auth(pid, uid, st):
                auth_calls[0] += 1
                return allow_peer[0] and st is not None and st.get("lock_verified") and not st["locked"] and uid == st["uid"]

            server = omamouse_input.RelayServer(
                socket_path=sock_path,
                seat_state_fn=count_seat,
                peer_auth_fn=count_auth,
                probe_fn=lambda p: (None, False),
                glob_fn=lambda: [],
            )
            server.seat_monitor.refresh_once(force_lock=True)
            server._sync_seat_state()
            initial_refreshes = refresh_calls[0]
            server.open_socket()
            bad_socks = []
            good_sock = None
            try:
                for _ in range(omamouse_input.MAX_CLIENTS + 4):
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.connect(sock_path)
                    bad_socks.append(s)
                server.accept_clients()
                self.assertEqual(len(server.clients), 0)
                self.assertEqual(refresh_calls[0], initial_refreshes)
                self.assertEqual(auth_calls[0], 0)

                seat_box[0] = dict(seat_box[0], uid=current_uid)
                server.seat_monitor.refresh_once(force_lock=True)
                server._sync_seat_state()
                after_uid_refreshes = refresh_calls[0]

                s_same_uid_bad = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s_same_uid_bad.connect(sock_path)
                bad_socks.append(s_same_uid_bad)
                server.accept_clients()
                self.assertEqual(len(server.clients), 0)
                self.assertEqual(refresh_calls[0], after_uid_refreshes)
                self.assertEqual(auth_calls[0], 1)

                allow_peer[0] = True
                good_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                good_sock.connect(sock_path)
                good_sock.settimeout(0.3)
                server.accept_clients()
                self.assertEqual(len(server.clients), 1)
                self.assertEqual(refresh_calls[0], after_uid_refreshes)
                initial = json.loads(good_sock.recv(4096).decode("utf-8").strip())
                self.assertEqual(initial["evt"], "devices")

                server.broadcast_pointer("left_down", dev_id="13:73")
                with self.assertRaises(socket.timeout):
                    good_sock.recv(4096)

                good_sock.sendall(b'{"cmd":"lease","unlocked":true}\n')
                server.step(0.05)

                server.broadcast_pointer("left_down", dev_id="13:99")
                with self.assertRaises(socket.timeout):
                    good_sock.recv(4096)

                server.broadcast_pointer("left_down", dev_id="13:73")
                evt = json.loads(good_sock.recv(4096).decode("utf-8").strip())
                self.assertEqual(evt, {"evt": "pointer", "name": "left_down"})

                seat_box[0] = dict(seat_box[0], locked=True)
                server.seat_monitor.refresh_once(force_lock=True)
                server._sync_seat_state()
                self.assertEqual(len(server.clients), 0)
                self.assertEqual(good_sock.recv(4096), b"")
            finally:
                for s in bad_socks:
                    s.close()
                if good_sock is not None:
                    good_sock.close()
                server.close()

    def test_new_session_stays_blocked_until_lock_check_confirms_unlocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "events.sock")
            current_uid = os.getuid()
            active_session = ["1"]
            lock_check_started = threading.Event()
            release_lock_check = threading.Event()

            def seat_fn(check_lock):
                sid = active_session[0]
                if not check_lock:
                    return {
                        "seat": "seat0",
                        "session": sid,
                        "uid": current_uid,
                        "devices": frozenset(("13:73",)),
                        "locked": True,
                        "lock_verified": False,
                    }
                if sid == "2":
                    lock_check_started.set()
                    release_lock_check.wait(2.0)
                return {
                    "seat": "seat0",
                    "session": sid,
                    "uid": current_uid,
                    "devices": frozenset(("13:73",)),
                    "locked": False,
                    "lock_verified": True,
                }

            server = omamouse_input.RelayServer(
                socket_path=sock_path,
                seat_state_fn=seat_fn,
                peer_auth_fn=lambda pid, uid, st: st is not None and st.get("lock_verified") and not st["locked"] and uid == st["uid"],
                probe_fn=lambda p: (None, False),
                glob_fn=lambda: [],
            )
            server.seat_monitor.refresh_once(force_lock=True)
            server._sync_seat_state()
            server.open_socket()
            s1 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s2_early = None
            s2_ready = None
            try:
                s1.connect(sock_path)
                s1.settimeout(0.3)
                server.accept_clients()
                self.assertEqual(len(server.clients), 1)
                s1.recv(4096)

                active_session[0] = "2"
                bg = threading.Thread(target=server.seat_monitor.refresh_once, kwargs={"force_lock": False})
                bg.start()
                self.assertTrue(lock_check_started.wait(1.0))

                mid_state = server.seat_monitor.get_state()
                self.assertEqual(mid_state["session"], "2")
                self.assertTrue(mid_state["locked"])
                self.assertFalse(mid_state["lock_verified"])

                server._sync_seat_state()
                self.assertEqual(len(server.clients), 0)
                self.assertEqual(s1.recv(4096), b"")

                s2_early = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s2_early.connect(sock_path)
                server.accept_clients()
                self.assertEqual(len(server.clients), 0)

                release_lock_check.set()
                bg.join(1.0)
                server._sync_seat_state()
                self.assertTrue(server.seat_state["lock_verified"])
                self.assertFalse(server.seat_state["locked"])

                s2_ready = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s2_ready.connect(sock_path)
                s2_ready.settimeout(0.3)
                server.accept_clients()
                self.assertEqual(len(server.clients), 1)
                s2_ready.recv(4096)
                s2_ready.sendall(b'{"cmd":"lease","unlocked":true}\n')
                server.step(0.05)
                server.broadcast_pointer("left_down", dev_id="13:73")
                evt = json.loads(s2_ready.recv(4096).decode("utf-8").strip())
                self.assertEqual(evt, {"evt": "pointer", "name": "left_down"})
            finally:
                release_lock_check.set()
                s1.close()
                if s2_early is not None:
                    s2_early.close()
                if s2_ready is not None:
                    s2_ready.close()
                server.close()

    def test_seat_switch_during_blocking_lock_query_discards_stale_snapshot(self):
        current_uid = os.getuid()
        active_session = ["1"]

        def seat_fn(check_lock):
            sid = active_session[0]
            if not check_lock:
                return {
                    "seat": "seat0",
                    "session": sid,
                    "uid": current_uid,
                    "devices": frozenset(("13:73",)),
                    "locked": True,
                    "lock_verified": False,
                }
            active_session[0] = "2"
            return {
                "seat": "seat0",
                "session": sid,
                "uid": current_uid,
                "devices": frozenset(("13:73",)),
                "locked": False,
                "lock_verified": True,
            }

        monitor = omamouse_input.SeatMonitor(seat_fn, poll_s=0.05, lock_poll_s=0.5)
        result = monitor.refresh_once(force_lock=True)
        self.assertIsNotNone(result)
        self.assertEqual(result["session"], "2")
        self.assertTrue(result["locked"])
        self.assertFalse(result["lock_verified"])
        self.assertFalse(monitor.cached_lock_verified)
        self.assertEqual(monitor.cached_lock_session, "")

    def test_lease_explicit_revoke_expiry_and_session_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "events.sock")
            current_uid = os.getuid()
            seat_box = [{
                "seat": "seat0",
                "session": "1",
                "uid": current_uid,
                "devices": frozenset(("13:73",)),
                "locked": False,
                "lock_verified": True,
            }]

            def seat_fn(check_lock):
                base = dict(seat_box[0])
                if not check_lock:
                    base["locked"] = True
                    base["lock_verified"] = False
                return base

            server = omamouse_input.RelayServer(
                socket_path=sock_path,
                seat_state_fn=seat_fn,
                peer_auth_fn=lambda pid, uid, st: st is not None and st.get("lock_verified") and not st["locked"] and uid == st["uid"],
                probe_fn=lambda p: (None, False),
                glob_fn=lambda: [],
                lease_ttl_s=0.15,
            )
            server.seat_monitor.refresh_once(force_lock=True)
            server._sync_seat_state()
            server.open_socket()
            cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                cli.connect(sock_path)
                cli.settimeout(0.15)
                server.accept_clients()
                cli.recv(4096)

                server.broadcast_pointer("left_down", dev_id="13:73")
                with self.assertRaises(socket.timeout):
                    cli.recv(4096)

                cli.sendall(b'{"cmd":"lease","unlocked":true}\n')
                server.step(0.05)
                server.broadcast_pointer("left_down", dev_id="13:73")
                evt = json.loads(cli.recv(4096).decode("utf-8").strip())
                self.assertEqual(evt, {"evt": "pointer", "name": "left_down"})

                cli.sendall(b'{"cmd":"revoke"}\n')
                server.step(0.05)
                server.broadcast_pointer("left_up", dev_id="13:73")
                with self.assertRaises(socket.timeout):
                    cli.recv(4096)

                cli.sendall(b'{"cmd":"lease","unlocked":true}\n')
                server.step(0.05)
                time.sleep(0.2)
                server.broadcast_pointer("right_down", dev_id="13:73")
                with self.assertRaises(socket.timeout):
                    cli.recv(4096)

                cli.sendall(b'{"cmd":"lease","unlocked":true}\n')
                server.step(0.05)
                seat_box[0] = dict(seat_box[0], session="2")
                server.seat_monitor.refresh_once(force_lock=True)
                server._sync_seat_state()
                server.broadcast_pointer("right_up", dev_id="13:73")
                with self.assertRaises(socket.timeout):
                    cli.recv(4096)
            finally:
                cli.close()
                server.close()

    def test_positive_lock_observation_never_overwritten_and_revokes_lease_immediately(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "events.sock")
            current_uid = os.getuid()
            explicit_locked = [False]
            loginctl_locked = [False]

            def seat_fn(check_lock):
                if explicit_locked[0]:
                    return {
                        "seat": "seat0",
                        "session": "1",
                        "uid": current_uid,
                        "devices": frozenset(("13:73",)),
                        "locked": True,
                        "lock_verified": True,
                    }
                if not check_lock:
                    return {
                        "seat": "seat0",
                        "session": "1",
                        "uid": current_uid,
                        "devices": frozenset(("13:73",)),
                        "locked": True,
                        "lock_verified": False,
                    }
                return {
                    "seat": "seat0",
                    "session": "1",
                    "uid": current_uid,
                    "devices": frozenset(("13:73",)),
                    "locked": loginctl_locked[0],
                    "lock_verified": True,
                }

            server = omamouse_input.RelayServer(
                socket_path=sock_path,
                seat_state_fn=seat_fn,
                peer_auth_fn=lambda pid, uid, st: st is not None and st.get("lock_verified") and not st["locked"] and uid == st["uid"],
                probe_fn=lambda p: (None, False),
                glob_fn=lambda: [],
            )
            server.seat_monitor.refresh_once(force_lock=True)
            server._sync_seat_state()
            server.open_socket()
            cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            cli2 = None
            try:
                cli.connect(sock_path)
                cli.settimeout(0.2)
                server.accept_clients()
                cli.recv(4096)
                cli.sendall(b'{"cmd":"lease","unlocked":true}\n')
                server.step(0.05)

                explicit_locked[0] = True
                res = server.seat_monitor.refresh_once(force_lock=False)
                self.assertTrue(res["locked"])
                self.assertTrue(res["lock_verified"])
                server.step(0.05)
                self.assertEqual(len(server.clients), 0)
                self.assertEqual(cli.recv(4096), b"")

                explicit_locked[0] = False
                server.seat_monitor.refresh_once(force_lock=True)
                server._sync_seat_state()

                cli2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                cli2.connect(sock_path)
                cli2.settimeout(0.15)
                server.accept_clients()
                cli2.recv(4096)
                cli2.sendall(b'{"cmd":"lease","unlocked":true}\n')
                server.step(0.05)

                explicit_locked[0] = True
                server.seat_monitor.refresh_once(force_lock=False)
                explicit_locked[0] = False
                server.seat_monitor.refresh_once(force_lock=True)

                server.broadcast_pointer("left_down", dev_id="13:73")
                with self.assertRaises(socket.timeout):
                    cli2.recv(4096)
            finally:
                cli.close()
                if cli2 is not None:
                    cli2.close()
                server.close()

        post_locked_phase = [0]

        def post_lock_seat_fn(check_lock):
            if check_lock:
                post_locked_phase[0] = 1
                return {
                    "seat": "seat0",
                    "session": "1",
                    "uid": current_uid,
                    "devices": frozenset(("13:73",)),
                    "locked": False,
                    "lock_verified": True,
                }
            if post_locked_phase[0] == 1:
                return {
                    "seat": "seat0",
                    "session": "1",
                    "uid": current_uid,
                    "devices": frozenset(("13:73",)),
                    "locked": True,
                    "lock_verified": True,
                }
            return {
                "seat": "seat0",
                "session": "1",
                "uid": current_uid,
                "devices": frozenset(("13:73",)),
                "locked": True,
                "lock_verified": False,
            }

        monitor = omamouse_input.SeatMonitor(post_lock_seat_fn, poll_s=0.05, lock_poll_s=0.5)
        result = monitor.refresh_once(force_lock=True)
        self.assertTrue(result["locked"])
        self.assertTrue(result["lock_verified"])
        self.assertTrue(monitor.cached_locked)

    def test_relay_rejects_stale_seq_and_drops_client_on_lock_revocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "events.sock")
            current_uid = os.getuid()
            seat_state = {
                "seat": "seat0",
                "session": "1",
                "uid": current_uid,
                "devices": frozenset(("13:73",)),
                "locked": False,
                "lock_verified": True,
            }

            def seat_fn(check_lock):
                base = dict(seat_state)
                if not check_lock:
                    base["locked"] = True
                    base["lock_verified"] = False
                return base

            server = omamouse_input.RelayServer(
                socket_path=sock_path,
                seat_state_fn=seat_fn,
                peer_auth_fn=lambda pid, uid, st: st is not None and st.get("lock_verified") and not st["locked"] and uid == st["uid"],
                probe_fn=lambda p: (None, False),
                glob_fn=lambda: [],
            )
            server.seat_monitor.refresh_once(force_lock=True)
            server._sync_seat_state()
            server.open_socket()
            cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                cli.connect(sock_path)
                cli.settimeout(0.15)
                server.accept_clients()
                cli.recv(4096)

                cli.sendall(b'{"cmd":"revoke","seq":2,"lock":false}\n{"cmd":"lease","unlocked":true,"seq":1}\n')
                server.step(0.05)
                server.broadcast_pointer("left_down", dev_id="13:73")
                with self.assertRaises(socket.timeout):
                    cli.recv(4096)

                cli.sendall(b'{"cmd":"revoke","seq":3,"lock":true}\n{"cmd":"lease","unlocked":true,"seq":4}\n')
                server.step(0.05)
                self.assertEqual(len(server.clients), 0)
                self.assertEqual(cli.recv(4096), b"")
            finally:
                cli.close()
                server.close()

    def test_readme_privileged_sha256_matches_files(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo_root, "README.md"), "r", encoding="utf-8") as fp:
            readme = fp.read()
        expected = {
            "omamouse-input": os.path.join(repo_root, "system", "omamouse_input.py"),
            "omamouse-input.service": os.path.join(repo_root, "system", "omamouse-input.service"),
            "70-omamouse-readonly.rules": os.path.join(repo_root, "udev", "70-omamouse-readonly.rules"),
        }
        for staged_name, file_path in expected.items():
            with open(file_path, "rb") as fp:
                actual = hashlib.sha256(fp.read()).hexdigest()
            pattern = r"([0-9a-f]{64})  \$stage/" + re.escape(staged_name)
            match = re.search(pattern, readme)
            self.assertIsNotNone(match, f"missing sha256 entry for {staged_name}")
            self.assertEqual(match.group(1), actual)


if __name__ == "__main__":
    unittest.main()
