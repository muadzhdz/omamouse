import hashlib
import json
import os
import re
import socket
import stat
import sys
import tempfile
import threading
import time
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "system"))
import omamouse_input


class RelayTests(unittest.TestCase):
    def _fake_char_stat(self, major, minor, ino=100, ctime_ns=1000, dev=5):
        return types.SimpleNamespace(
            st_mode=stat.S_IFCHR | 0o660,
            st_rdev=os.makedev(major, minor),
            st_dev=dev,
            st_ino=ino,
            st_ctime_ns=ctime_ns,
        )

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

    def test_read_active_seat_validates_session_type_remote_and_explicit_lock(self):
        with tempfile.TemporaryDirectory() as seats, tempfile.TemporaryDirectory() as sessions:
            with open(os.path.join(seats, "seat0"), "w", encoding="utf-8") as fp:
                fp.write("ACTIVE=1\nACTIVE_UID=1000\n")
            with open(os.path.join(sessions, "1"), "w", encoding="utf-8") as fp:
                fp.write("UID=1000\nSEAT=seat0\nSTATE=active\nREMOTE=0\nTYPE=wayland\nDEVICES=13:73 13:74\n")
            state = omamouse_input.read_active_seat(seats, sessions)
            self.assertEqual(state["uid"], 1000)
            self.assertEqual(state["session"], "1")
            self.assertEqual(state["devices"], frozenset(("13:73", "13:74")))
            self.assertFalse(state["explicit_locked"])

            with open(os.path.join(sessions, "1"), "w", encoding="utf-8") as fp:
                fp.write("UID=1000\nSEAT=seat0\nSTATE=active\nREMOTE=0\nTYPE=wayland\nLOCKED=1\nDEVICES=13:73\n")
            locked = omamouse_input.read_active_seat(seats, sessions)
            self.assertTrue(locked["explicit_locked"])

            with open(os.path.join(sessions, "1"), "w", encoding="utf-8") as fp:
                fp.write("UID=1000\nSEAT=seat0\nSTATE=active\nREMOTE=1\nTYPE=wayland\n")
            self.assertIsNone(omamouse_input.read_active_seat(seats, sessions))

            with open(os.path.join(sessions, "1"), "w", encoding="utf-8") as fp:
                fp.write("UID=1000\nSEAT=seat0\nSTATE=closing\nREMOTE=0\nTYPE=wayland\n")
            self.assertIsNone(omamouse_input.read_active_seat(seats, sessions))

            with open(os.path.join(seats, "seat0"), "w", encoding="utf-8") as fp:
                fp.write("ACTIVE=../bad\nACTIVE_UID=1000\n")
            self.assertIsNone(omamouse_input.read_active_seat(seats, sessions))

    def test_grant_and_revoke_acl_tracks_only_omamouse_created_grants(self):
        with tempfile.TemporaryDirectory() as tmp:
            grants_dir = os.path.join(tmp, "grants")
            dev_fresh = "/dev/input/event10"
            dev_preexisting = "/dev/input/event11"
            dev_replaced_same_rdev = "/dev/input/event12"
            dev_admin_changed_perm = "/dev/input/event13"
            dev_admin_reapplied = "/dev/input/event14"
            dev_removed = "/dev/input/event15"

            stats = {
                dev_fresh: self._fake_char_stat(13, 74, ino=101, ctime_ns=1000),
                dev_preexisting: self._fake_char_stat(13, 75, ino=102, ctime_ns=1000),
                dev_replaced_same_rdev: self._fake_char_stat(13, 76, ino=103, ctime_ns=1000),
                dev_admin_changed_perm: self._fake_char_stat(13, 77, ino=104, ctime_ns=1000),
                dev_admin_reapplied: self._fake_char_stat(13, 78, ino=105, ctime_ns=1000),
                dev_removed: self._fake_char_stat(13, 79, ino=106, ctime_ns=1000),
            }
            acls = {
                dev_fresh: "user::rw-\ngroup::rw-\nother::---\n",
                dev_preexisting: "user::rw-\ngroup::rw-\ngroup:omamouse:r--\nmask::rw-\nother::---\n",
                dev_replaced_same_rdev: "user::rw-\ngroup::rw-\nother::---\n",
                dev_admin_changed_perm: "user::rw-\ngroup::rw-\nother::---\n",
                dev_admin_reapplied: "user::rw-\ngroup::rw-\nother::---\n",
                dev_removed: "user::rw-\ngroup::rw-\nother::---\n",
            }
            setfacl_calls = []

            def fake_stat(path):
                if path not in stats:
                    raise FileNotFoundError(path)
                return stats[path]

            def fake_getfacl(path):
                return acls.get(path)

            def fake_setfacl(args):
                setfacl_calls.append(list(args))
                target = args[-1]
                if "-m" in args:
                    acls[target] = "user::rw-\ngroup::rw-\ngroup:omamouse:r--\nmask::rw-\nother::---\n"
                    cur = stats[target]
                    stats[target] = self._fake_char_stat(
                        os.major(cur.st_rdev),
                        os.minor(cur.st_rdev),
                        ino=cur.st_ino,
                        ctime_ns=cur.st_ctime_ns + 50,
                        dev=cur.st_dev,
                    )
                return True

            for path in (
                dev_fresh,
                dev_preexisting,
                dev_replaced_same_rdev,
                dev_admin_changed_perm,
                dev_admin_reapplied,
                dev_removed,
            ):
                self.assertTrue(
                    omamouse_input.grant_device_acl(
                        path,
                        grants_dir=grants_dir,
                        stat_fn=fake_stat,
                        getfacl_fn=fake_getfacl,
                        setfacl_fn=fake_setfacl,
                    )
                )

            self.assertEqual(
                setfacl_calls,
                [
                    ["-n", "-m", "g:omamouse:r", "--", dev_fresh],
                    ["-n", "-m", "g:omamouse:r", "--", dev_replaced_same_rdev],
                    ["-n", "-m", "g:omamouse:r", "--", dev_admin_changed_perm],
                    ["-n", "-m", "g:omamouse:r", "--", dev_admin_reapplied],
                    ["-n", "-m", "g:omamouse:r", "--", dev_removed],
                ],
            )

            setfacl_calls.clear()
            self.assertTrue(
                omamouse_input.grant_device_acl(
                    dev_fresh,
                    grants_dir=grants_dir,
                    stat_fn=fake_stat,
                    getfacl_fn=fake_getfacl,
                    setfacl_fn=fake_setfacl,
                )
            )
            self.assertEqual(setfacl_calls, [])

            stats[dev_replaced_same_rdev] = self._fake_char_stat(13, 76, ino=999, ctime_ns=1050)
            acls[dev_admin_changed_perm] = "user::rw-\ngroup::rw-\ngroup:omamouse:rw-\nmask::rw-\nother::---\n"
            stats[dev_admin_changed_perm] = self._fake_char_stat(13, 77, ino=104, ctime_ns=2000)
            stats[dev_admin_reapplied] = self._fake_char_stat(13, 78, ino=105, ctime_ns=3000)
            self.assertTrue(omamouse_input.forget_device_acl(dev_removed, grants_dir=grants_dir))

            self.assertTrue(
                omamouse_input.grant_device_acl(
                    dev_admin_reapplied,
                    grants_dir=grants_dir,
                    stat_fn=fake_stat,
                    getfacl_fn=fake_getfacl,
                    setfacl_fn=fake_setfacl,
                )
            )
            self.assertEqual(setfacl_calls, [])

            revoked = omamouse_input.revoke_granted_acls(
                grants_dir=grants_dir,
                stat_fn=fake_stat,
                getfacl_fn=fake_getfacl,
                setfacl_fn=fake_setfacl,
            )
            self.assertEqual(revoked, 1)
            self.assertEqual(setfacl_calls, [["-n", "-x", "g:omamouse", "--", dev_fresh]])
            self.assertFalse(os.path.exists(grants_dir))

    def test_empty_devices_fails_closed_for_device_reports_and_forwarding(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "events.sock")
            current_uid = os.getuid()
            seat_box = [{
                "seat": "seat0",
                "session": "1",
                "uid": current_uid,
                "devices": frozenset(),
                "explicit_locked": False,
            }]
            broker_box = [(
                {"session": "1", "uid": current_uid, "locked": False, "verified": True},
                time.monotonic(),
            )]

            server = omamouse_input.RelayServer(
                socket_path=sock_path,
                seat_state_fn=lambda: dict(seat_box[0]),
                broker_state_fn=lambda: broker_box[0],
                probe_fn=lambda p: (None, False),
                glob_fn=lambda: [],
            )
            server.devices["/dev/input/event0"] = {
                "path": "/dev/input/event0",
                "fd": -1,
                "dev_id": "13:73",
                "seat": "seat0",
                "name": "Mouse",
            }
            server.seat_monitor.refresh_once()
            server._sync_seat_state()
            self.assertIsNone(server.seat_state)
            self.assertEqual(server._active_device_names(), [])

            server.open_socket()
            cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            cli2 = None
            try:
                cli.connect(sock_path)
                cli.settimeout(0.2)
                server.accept_clients()
                self.assertEqual(len(server.clients), 0)
                self.assertEqual(cli.recv(256), b"")

                seat_box[0] = dict(seat_box[0], devices=frozenset(("13:73",)))
                broker_box[0] = (
                    {"session": "1", "uid": current_uid, "locked": False, "verified": True},
                    time.monotonic(),
                )
                server.seat_monitor.refresh_once()
                server._sync_seat_state()
                self.assertEqual(server._active_device_names(), ["Mouse"])

                cli2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                cli2.connect(sock_path)
                cli2.settimeout(0.2)
                server.accept_clients()
                self.assertEqual(len(server.clients), 1)
                initial = json.loads(cli2.recv(4096).decode("utf-8").strip())
                self.assertEqual(initial["names"], ["Mouse"])

                server.broadcast_pointer("left_down", dev_id=None)
                with self.assertRaises(socket.timeout):
                    cli2.recv(4096)

                server.broadcast_pointer("left_down", dev_id="13:99")
                with self.assertRaises(socket.timeout):
                    cli2.recv(4096)

                server.broadcast_pointer("left_down", dev_id="13:73")
                evt = json.loads(cli2.recv(4096).decode("utf-8").strip())
                self.assertEqual(evt, {"evt": "pointer", "name": "left_down"})

                seat_box[0] = dict(seat_box[0], devices=frozenset())
                server.seat_monitor.refresh_once()
                server._sync_seat_state()
                self.assertEqual(len(server.clients), 0)
                self.assertEqual(server._active_device_names(), [])
                self.assertEqual(cli2.recv(256), b"")
            finally:
                cli.close()
                if cli2 is not None:
                    cli2.close()
                server.devices.clear()
                server.close()

    def test_relay_enforces_independent_broker_lock_state_and_one_way_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "events.sock")
            current_uid = os.getuid()
            seat_box = [{
                "seat": "seat0",
                "session": "1",
                "uid": current_uid + 1,
                "devices": frozenset(("13:73",)),
                "explicit_locked": False,
            }]
            broker_box = [(
                {"session": "1", "uid": current_uid + 1, "locked": False, "verified": True},
                time.monotonic(),
            )]

            server = omamouse_input.RelayServer(
                socket_path=sock_path,
                seat_state_fn=lambda: dict(seat_box[0]),
                broker_state_fn=lambda: broker_box[0],
                probe_fn=lambda p: (None, False),
                glob_fn=lambda: [],
                lock_freshness_s=0.15,
            )
            server.seat_monitor.refresh_once()
            server._sync_seat_state()
            server.open_socket()
            socks = []
            try:
                wrong_uid = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                wrong_uid.connect(sock_path)
                socks.append(wrong_uid)
                server.accept_clients()
                self.assertEqual(len(server.clients), 0)

                seat_box[0] = dict(seat_box[0], uid=current_uid)
                broker_box[0] = (
                    {"session": "1", "uid": current_uid, "locked": False, "verified": True},
                    time.monotonic(),
                )
                server.seat_monitor.refresh_once()
                server._sync_seat_state()

                cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                cli.connect(sock_path)
                cli.settimeout(0.2)
                socks.append(cli)
                server.accept_clients()
                self.assertEqual(len(server.clients), 1)
                cli.recv(4096)

                server.broadcast_pointer("left_down", dev_id="13:73")
                evt = json.loads(cli.recv(4096).decode("utf-8").strip())
                self.assertEqual(evt, {"evt": "pointer", "name": "left_down"})

                cli.sendall(b'{"cmd":"lease","unlocked":true}\n')
                server.step(0.05)
                self.assertEqual(len(server.clients), 0)
                try:
                    self.assertEqual(cli.recv(256), b"")
                except ConnectionResetError:
                    pass

                cli2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                cli2.connect(sock_path)
                cli2.settimeout(0.2)
                socks.append(cli2)
                server.accept_clients()
                self.assertEqual(len(server.clients), 1)
                cli2.recv(4096)

                time.sleep(0.2)
                server.seat_monitor.refresh_once()
                server._sync_seat_state()
                self.assertEqual(len(server.clients), 0)
                self.assertEqual(cli2.recv(256), b"")

                broker_box[0] = (
                    {"session": "1", "uid": current_uid, "locked": False, "verified": True},
                    time.monotonic(),
                )
                server.seat_monitor.refresh_once()
                server._sync_seat_state()
                cli3 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                cli3.connect(sock_path)
                cli3.settimeout(0.2)
                socks.append(cli3)
                server.accept_clients()
                self.assertEqual(len(server.clients), 1)
                cli3.recv(4096)

                broker_box[0] = (
                    {"session": "1", "uid": current_uid, "locked": True, "verified": True},
                    time.monotonic(),
                )
                server.seat_monitor.refresh_once()
                server.step(0.05)
                self.assertEqual(len(server.clients), 0)
                self.assertEqual(cli3.recv(256), b"")
            finally:
                for s in socks:
                    s.close()
                server.close()

    def test_relay_expires_cached_unlock_and_evicts_even_when_seat_monitor_stalls(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "events.sock")
            current_uid = os.getuid()
            seat_state = {
                "seat": "seat0",
                "session": "1",
                "uid": current_uid,
                "devices": frozenset(("13:73",)),
                "explicit_locked": False,
            }
            broker_box = [(
                {"session": "1", "uid": current_uid, "locked": False, "verified": True},
                time.monotonic(),
            )]

            server = omamouse_input.RelayServer(
                socket_path=sock_path,
                seat_state_fn=lambda: dict(seat_state),
                broker_state_fn=lambda: broker_box[0],
                probe_fn=lambda p: (None, False),
                glob_fn=lambda: [],
                lock_freshness_s=0.12,
            )
            server.seat_monitor.refresh_once()
            server._sync_seat_state()
            server.open_socket()
            cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            late = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            disc_cli = None
            try:
                cli.connect(sock_path)
                cli.settimeout(0.2)
                server.accept_clients()
                self.assertEqual(len(server.clients), 1)
                cli.recv(4096)

                time.sleep(0.15)
                server.broadcast_pointer("left_down", dev_id="13:73")
                self.assertEqual(len(server.clients), 0)
                self.assertEqual(cli.recv(256), b"")

                late.connect(sock_path)
                late.settimeout(0.2)
                server.accept_clients()
                self.assertEqual(len(server.clients), 0)
                self.assertEqual(late.recv(256), b"")

                broker_box[0] = (
                    {"session": "1", "uid": current_uid, "locked": False, "verified": True},
                    time.monotonic(),
                )
                server.seat_monitor.refresh_once()
                server._sync_seat_state()

                disc_cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                disc_cli.connect(sock_path)
                disc_cli.settimeout(0.2)
                server.accept_clients()
                self.assertEqual(len(server.clients), 1)
                disc_cli.recv(4096)

                broker_box[0] = (None, 0.0)
                server._sync_seat_state()
                self.assertEqual(len(server.clients), 0)
                self.assertEqual(disc_cli.recv(256), b"")
            finally:
                cli.close()
                late.close()
                if disc_cli is not None:
                    disc_cli.close()
                server.close()

    def test_seat_monitor_rechecks_seat_after_broker_and_preserves_explicit_lock(self):
        current_uid = os.getuid()
        phase = [0]

        def switching_seat():
            phase[0] += 1
            return {
                "seat": "seat0",
                "session": "1" if phase[0] == 1 else "2",
                "uid": current_uid,
                "devices": frozenset(("13:73",)),
                "explicit_locked": False,
            }

        monitor = omamouse_input.SeatMonitor(
            switching_seat,
            broker_state_fn=lambda: (
                {"session": "1", "uid": current_uid, "locked": False, "verified": True},
                time.monotonic(),
            ),
        )
        res = monitor.refresh_once()
        self.assertTrue(res["locked"])

        post_phase = [0]

        def post_locked_seat():
            post_phase[0] += 1
            return {
                "seat": "seat0",
                "session": "1",
                "uid": current_uid,
                "devices": frozenset(("13:73",)),
                "explicit_locked": post_phase[0] > 1,
            }

        monitor2 = omamouse_input.SeatMonitor(
            post_locked_seat,
            broker_state_fn=lambda: (
                {"session": "1", "uid": current_uid, "locked": False, "verified": True},
                time.monotonic(),
            ),
        )
        res2 = monitor2.refresh_once()
        self.assertTrue(res2["locked"])
        self.assertTrue(res2["lock_verified"])

    def test_lock_broker_client_streams_and_clears_on_disconnect(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "status.sock")
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(sock_path)
            srv.listen(4)
            srv.settimeout(2.0)
            updates = threading.Event()
            client = omamouse_input.LockBrokerClient(socket_path=sock_path, on_update=updates.set)
            client.start()
            try:
                conn, _ = srv.accept()
                conn.sendall(b'{"evt":"seat","session":"1","uid":1000,"locked":false,"verified":true}\n')
                self.assertTrue(updates.wait(1.0))
                state, ts = client.get_state()
                self.assertEqual(state, {"session": "1", "uid": 1000, "locked": False, "verified": True})
                self.assertGreater(ts, 0.0)

                updates.clear()
                conn.close()
                self.assertTrue(updates.wait(1.0))
                state2, ts2 = client.get_state()
                self.assertIsNone(state2)
                self.assertEqual(ts2, 0.0)
            finally:
                client.stop()
                srv.close()

    def test_readme_privileged_sha256_matches_files(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo_root, "README.md"), "r", encoding="utf-8") as fp:
            readme = fp.read()
        expected = {
            "omamouse-input": os.path.join(repo_root, "system", "omamouse_input.py"),
            "omamouse-lock": os.path.join(repo_root, "system", "omamouse_lock.py"),
            "omamouse-input.service": os.path.join(repo_root, "system", "omamouse-input.service"),
            "omamouse-lock.service": os.path.join(repo_root, "system", "omamouse-lock.service"),
            "70-omamouse-readonly.rules": os.path.join(repo_root, "udev", "70-omamouse-readonly.rules"),
        }
        for staged_name, file_path in expected.items():
            with open(file_path, "rb") as fp:
                actual = hashlib.sha256(fp.read()).hexdigest()
            pattern = r"([0-9a-f]{64})  \$stage/" + re.escape(staged_name)
            match = re.search(pattern, readme)
            self.assertIsNotNone(match, f"missing sha256 entry for {staged_name}")
            self.assertEqual(match.group(1), actual)
        self.assertIn("sudo systemctl restart omamouse-lock.service omamouse-input.service", readme)
        self.assertIn("InvocationID", readme)
        self.assertIn('state=$(systemctl show -p ActiveState --value "$unit")', readme)


if __name__ == "__main__":
    unittest.main()
