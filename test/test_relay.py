import json
import os
import socket
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "system"))
import omamouse_input


class RelayTests(unittest.TestCase):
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

    def test_read_active_seat_uid_validates_seat_and_session(self):
        with tempfile.TemporaryDirectory() as seats, tempfile.TemporaryDirectory() as sessions:
            with open(os.path.join(seats, "seat0"), "w", encoding="utf-8") as fp:
                fp.write("ACTIVE=1\nACTIVE_UID=1000\n")
            with open(os.path.join(sessions, "1"), "w", encoding="utf-8") as fp:
                fp.write("UID=1000\nSTATE=active\n")
            self.assertEqual(omamouse_input.read_active_seat_uid(seats, sessions), 1000)

            with open(os.path.join(sessions, "1"), "w", encoding="utf-8") as fp:
                fp.write("UID=1000\nSTATE=closing\n")
            self.assertIsNone(omamouse_input.read_active_seat_uid(seats, sessions))

            with open(os.path.join(seats, "seat0"), "w", encoding="utf-8") as fp:
                fp.write("ACTIVE=../bad\nACTIVE_UID=1000\n")
            self.assertIsNone(omamouse_input.read_active_seat_uid(seats, sessions))

    def test_relay_server_scopes_delivery_to_active_seat_uid(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "events.sock")
            current_uid = os.getuid()
            active = [current_uid]
            server = omamouse_input.RelayServer(
                socket_path=sock_path,
                seat_uid_fn=lambda: active[0],
                probe_fn=lambda p: (None, False),
                glob_fn=lambda: [],
            )
            server.open_socket()
            cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                cli.connect(sock_path)
                cli.settimeout(0.3)
                server.accept_clients()
                initial = cli.recv(4096).decode("utf-8").strip()
                self.assertEqual(json.loads(initial)["evt"], "devices")

                server.broadcast_pointer("left_down")
                evt = json.loads(cli.recv(4096).decode("utf-8").strip())
                self.assertEqual(evt, {"evt": "pointer", "name": "left_down"})

                active[0] = current_uid + 1
                server._refresh_active_uid(force=True)
                server.broadcast_pointer("right_down")
                with self.assertRaises(socket.timeout):
                    cli.recv(4096)
            finally:
                cli.close()
                server.close()


if __name__ == "__main__":
    unittest.main()
