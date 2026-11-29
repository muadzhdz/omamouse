import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import engine


class FakePulse:
    def __init__(self):
        self.writes = []

    def pa_simple_new(self, *args):
        return 1

    def pa_simple_write(self, handle, data, length, err):
        self.writes.append(bytes(data))
        return 0

    def pa_simple_free(self, handle):
        return None

    def pa_strerror(self, code):
        return b"ok"


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.soundpacks_dir = os.path.join(self.project_root, "soundpacks")

    def test_all_eleven_real_soundpacks_decode_and_have_unique_scrolls(self):
        packs = sorted(os.listdir(self.soundpacks_dir))
        self.assertEqual(len(packs), 11)
        scroll_hashes = set()
        for slug in packs:
            pack_dir = os.path.join(self.soundpacks_dir, slug)
            with open(os.path.join(pack_dir, "config.json"), "r", encoding="utf-8") as fp:
                cfg = json.load(fp)
            bank, failed = engine.decode_sound_bank(pack_dir, cfg["sounds"], engine.DEFAULT_RATE)
            self.assertEqual(failed, [], f"pack {slug} failed: {failed}")
            for event_name in ("left_down", "left_up", "right_down", "right_up", "middle_down", "side_down", "scroll_up", "scroll_down"):
                self.assertIn(event_name, bank)
                self.assertGreater(len(bank[event_name]), 0)
            scroll_hashes.add(bank["scroll_up"][0].tobytes())
        self.assertEqual(len(scroll_hashes), 11)

    def test_mixer_respects_pause_and_independent_volumes(self):
        events = []
        lib = FakePulse()
        mixer = engine.Mixer(lib, events.append)
        pack_dir = os.path.join(self.soundpacks_dir, "logitech-mx-master-3")
        with open(os.path.join(pack_dir, "config.json"), "r", encoding="utf-8") as fp:
            cfg = json.load(fp)
        mixer.bank, _ = engine.decode_sound_bank(pack_dir, cfg["sounds"], engine.DEFAULT_RATE)
        mixer.stream = engine.Stream(lib, engine.DEFAULT_RATE)

        mixer.set_volumes(80, 0)
        self.assertTrue(mixer.trigger("left_down"))
        self.assertFalse(mixer.trigger("scroll_up"))

        mixer.set_paused(True)
        self.assertFalse(mixer.trigger("left_down", preview=False))
        self.assertTrue(mixer.trigger("left_down", preview=True))
        chunk = mixer.mix()
        self.assertEqual(len(chunk), mixer.chunk_samples * 2)

    def test_evdev_event_mapping_handles_clicks_and_scroll(self):
        triggered = []

        class StubMixer:
            def trigger(self, name, preview=False):
                triggered.append(name)

        watcher = engine.EvdevWatcher(StubMixer(), lambda _: None)
        dev_rel = {"has_rel_wheel": True, "hi_res_accum": 0, "hi_res_h_accum": 0}
        watcher._handle_event(dev_rel, engine.EV_KEY, engine.BTN_LEFT, 1)
        watcher._handle_event(dev_rel, engine.EV_KEY, engine.BTN_LEFT, 0)
        watcher._handle_event(dev_rel, engine.EV_KEY, engine.BTN_RIGHT, 1)
        watcher._handle_event(dev_rel, engine.EV_REL, engine.REL_WHEEL, 1)
        watcher._handle_event(dev_rel, engine.EV_REL, engine.REL_WHEEL, -1)
        watcher._handle_event(dev_rel, engine.EV_REL, engine.REL_WHEEL_HI_RES, 120)
        self.assertEqual(triggered, ["left_down", "left_up", "right_down", "scroll_up", "scroll_down"])

        triggered.clear()
        dev_hires = {"has_rel_wheel": False, "hi_res_accum": 0, "hi_res_h_accum": 0}
        watcher._handle_event(dev_hires, engine.EV_REL, engine.REL_WHEEL_HI_RES, 60)
        watcher._handle_event(dev_hires, engine.EV_REL, engine.REL_WHEEL_HI_RES, 60)
        watcher._handle_event(dev_hires, engine.EV_REL, engine.REL_WHEEL_HI_RES, -120)
        self.assertEqual(triggered, ["scroll_up", "scroll_down"])

    def test_touchpad_two_finger_scroll_and_taps(self):
        triggered = []

        class StubMixer:
            def trigger(self, name, preview=False):
                triggered.append(name)

        watcher = engine.EvdevWatcher(StubMixer(), lambda _: None)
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
        watcher._handle_event(tp, engine.EV_KEY, engine.BTN_TOUCH, 1, now=1.0)
        watcher._handle_event(tp, engine.EV_ABS, engine.ABS_X, 500, now=1.01)
        watcher._handle_event(tp, engine.EV_ABS, engine.ABS_Y, 500, now=1.01)
        watcher._handle_event(tp, engine.EV_KEY, engine.BTN_TOUCH, 0, now=1.08)

        watcher._handle_event(tp, engine.EV_KEY, engine.BTN_TOUCH, 1, now=2.0)
        watcher._handle_event(tp, engine.EV_KEY, engine.BTN_TOOL_DOUBLETAP, 1, now=2.01)
        watcher._handle_event(tp, engine.EV_KEY, engine.BTN_TOOL_DOUBLETAP, 0, now=2.06)
        watcher._handle_event(tp, engine.EV_KEY, engine.BTN_TOUCH, 0, now=2.07)

        watcher._handle_event(tp, engine.EV_KEY, engine.BTN_TOUCH, 1, now=3.0)
        watcher._handle_event(tp, engine.EV_KEY, engine.BTN_TOOL_DOUBLETAP, 1, now=3.01)
        watcher._handle_event(tp, engine.EV_ABS, engine.ABS_Y, 400, now=3.02)
        watcher._handle_event(tp, engine.EV_ABS, engine.ABS_Y, 350, now=3.05)
        watcher._handle_event(tp, engine.EV_ABS, engine.ABS_Y, 400, now=3.09)
        watcher._handle_event(tp, engine.EV_KEY, engine.BTN_TOOL_DOUBLETAP, 0, now=3.35)
        watcher._handle_event(tp, engine.EV_KEY, engine.BTN_TOUCH, 0, now=3.36)

        self.assertEqual(triggered, ["left_down", "right_down", "scroll_up", "scroll_down"])

    def test_pointer_motion_does_not_trigger_audio(self):
        triggered = []

        class StubMixer:
            def trigger(self, name, preview=False):
                triggered.append(name)

        watcher = engine.EvdevWatcher(StubMixer(), lambda _: None)
        dev = {"has_rel_wheel": True, "hi_res_accum": 0, "hi_res_h_accum": 0}
        watcher._handle_event(dev, engine.EV_REL, 0, 15)
        watcher._handle_event(dev, engine.EV_REL, 1, -20)
        self.assertEqual(triggered, [])
        watcher.ignored_paths.add("/dev/input/event0")
        watcher.request_rescan()
        self.assertEqual(len(watcher.ignored_paths), 0)


if __name__ == "__main__":
    unittest.main()
