import json
import os
import socket
import sys
import tempfile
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

            seat_open = {"seat": "seat0", "session": "1", "uid": 1000, "devices": frozenset(("13:73",)), "locked": False}
            seat_locked = dict(seat_open, locked=True)

            self.assertTrue(omamouse_input.verify_peer_process(201, 1000, seat_open, proc_root=proc_root))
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
            }]
            refresh_calls = [0]
            auth_calls = [0]
            allow_peer = [False]

            def count_seat(check_lock):
                refresh_calls[0] += 1
                return seat_box[0]

            def count_auth(pid, uid, st):
                auth_calls[0] += 1
                return allow_peer[0] and st is not None and not st["locked"] and uid == st["uid"]

            server = omamouse_input.RelayServer(
                socket_path=sock_path,
                seat_state_fn=count_seat,
                peer_auth_fn=count_auth,
                probe_fn=lambda p: (None, False),
                glob_fn=lambda: [],
            )
            server.seat_monitor.refresh_once(force_lock=True)
            server._sync_seat_state()
            self.assertEqual(refresh_calls[0], 1)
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
                self.assertEqual(refresh_calls[0], 1)
                self.assertEqual(auth_calls[0], 0)

                seat_box[0] = dict(seat_box[0], uid=current_uid)
                server.seat_monitor.refresh_once(force_lock=True)
                server._sync_seat_state()
                self.assertEqual(refresh_calls[0], 2)

                s_same_uid_bad = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s_same_uid_bad.connect(sock_path)
                bad_socks.append(s_same_uid_bad)
                server.accept_clients()
                self.assertEqual(len(server.clients), 0)
                self.assertEqual(refresh_calls[0], 2)
                self.assertEqual(auth_calls[0], 1)

                allow_peer[0] = True
                good_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                good_sock.connect(sock_path)
                good_sock.settimeout(0.3)
                server.accept_clients()
                self.assertEqual(len(server.clients), 1)
                self.assertEqual(refresh_calls[0], 2)
                initial = json.loads(good_sock.recv(4096).decode("utf-8").strip())
                self.assertEqual(initial["evt"], "devices")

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


if __name__ == "__main__":
    unittest.main()
