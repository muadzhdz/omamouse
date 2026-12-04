import array
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from unittest import mock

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

    def _write_wav(self, path, rate, frames, channels=1):
        with wave.open(path, "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(b"\x00\x00" * frames * channels)

    def test_decode_limits_reject_oversized_long_and_excess_bank_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            long_wav = os.path.join(tmp, "long.wav")
            self._write_wav(long_wav, engine.DEFAULT_RATE, engine.DEFAULT_RATE * 3)
            with self.assertRaisesRegex(engine.DecodeError, "too long"):
                engine.decode_file(long_wav, engine.DEFAULT_RATE, max_duration_s=1.0)

            short_wav = os.path.join(tmp, "short.wav")
            self._write_wav(short_wav, engine.DEFAULT_RATE, 480)
            with self.assertRaisesRegex(engine.DecodeError, "file too large"):
                engine.decode_file(short_wav, engine.DEFAULT_RATE, max_file_bytes=64)

            ok_a = os.path.join(tmp, "a.wav")
            ok_b = os.path.join(tmp, "b.wav")
            self._write_wav(ok_a, engine.DEFAULT_RATE, 4800)
            self._write_wav(ok_b, engine.DEFAULT_RATE, 4800)
            bank, failed = engine.decode_sound_bank(
                tmp,
                {"left_down": ["a.wav", "b.wav"]},
                engine.DEFAULT_RATE,
                max_bank_bytes=4800 * 4,
            )
            self.assertEqual(len(bank.get("left_down", [])), 1)
            self.assertTrue(any("bank memory limit exceeded" in item for item in failed))

            bank2, failed2 = engine.decode_sound_bank(
                tmp,
                {"left_down": ["a.wav", "b.wav"]},
                engine.DEFAULT_RATE,
                max_bank_files=1,
            )
            self.assertEqual(len(bank2.get("left_down", [])), 1)
            self.assertTrue(any("too many files" in item for item in failed2))

    def test_decode_sound_bank_rejects_symlinks_escaping_directory(self):
        with tempfile.TemporaryDirectory() as outer, tempfile.TemporaryDirectory() as pack_dir:
            outside_wav = os.path.join(outer, "secret.wav")
            self._write_wav(outside_wav, engine.DEFAULT_RATE, 480)
            link_path = os.path.join(pack_dir, "escape.wav")
            os.symlink(outside_wav, link_path)
            inside_wav = os.path.join(pack_dir, "ok.wav")
            self._write_wav(inside_wav, engine.DEFAULT_RATE, 480)
            bank, failed = engine.decode_sound_bank(
                pack_dir,
                {"left_down": ["escape.wav", "ok.wav"]},
                engine.DEFAULT_RATE,
            )
            self.assertEqual(len(bank.get("left_down", [])), 1)
            self.assertTrue(any("path escapes soundpack" in item for item in failed))

    def test_decode_ffmpeg_times_out_and_cancels_cleanly(self):
        real_popen = subprocess.Popen

        def spawn_sleeper(cmd, **kwargs):
            return real_popen([sys.executable, "-c", "import time; time.sleep(10)"], **kwargs)

        with mock.patch.object(engine.subprocess, "Popen", side_effect=spawn_sleeper):
            t0 = time.monotonic()
            with self.assertRaisesRegex(engine.DecodeError, "decode timed out"):
                engine.decode_ffmpeg("fake.ogg", engine.DEFAULT_RATE, timeout_s=0.15)
            self.assertLess(time.monotonic() - t0, 1.5)

            cancel = threading.Event()
            timer = threading.Timer(0.1, cancel.set)
            timer.start()
            try:
                t1 = time.monotonic()
                with self.assertRaisesRegex(engine.DecodeError, "cancelled"):
                    engine.decode_ffmpeg("fake.ogg", engine.DEFAULT_RATE, timeout_s=5.0, cancel_event=cancel)
                self.assertLess(time.monotonic() - t1, 1.5)
            finally:
                timer.cancel()

    def test_pause_stays_responsive_during_slow_soundpack_load(self):
        events = []
        lib = FakePulse()
        mixer = engine.Mixer(lib, events.append)
        mixer.stream = engine.Stream(lib, engine.DEFAULT_RATE)
        watcher = engine.EvdevWatcher(mixer, events.append)

        load_started = threading.Event()
        release_load = threading.Event()

        def slow_decode(directory, sound_map, rate, cancel_event=None):
            load_started.set()
            while not release_load.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    return {}, []
                release_load.wait(0.02)
            return {"left_down": [array.array("h", [100, 100])]}, []

        loader = engine.SoundLoader(mixer, events.append, decode_fn=slow_decode)
        loader.start()
        cmd_queue = queue.Queue()

        def line_iter():
            while True:
                item = cmd_queue.get()
                if item is None:
                    return
                yield item

        serve_thread = threading.Thread(
            target=engine.serve,
            args=(line_iter(), mixer, watcher, events.append, loader),
            daemon=True,
        )
        serve_thread.start()
        try:
            cmd_queue.put(json.dumps({"cmd": "load", "dir": "/tmp/pack", "sounds": {"left_down": ["a.wav"]}, "request": 1}))
            self.assertTrue(load_started.wait(1.0))

            cmd_queue.put(json.dumps({"cmd": "pause", "value": True}))
            deadline = time.monotonic() + 1.0
            while not mixer.paused and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(mixer.paused)
            self.assertFalse(any(evt.get("evt") == "loaded" for evt in events))

            release_load.set()
            self.assertTrue(loader.wait_idle(2.0))
            self.assertTrue(mixer.paused)
            self.assertTrue(any(evt.get("evt") == "loaded" and evt.get("request") == 1 for evt in events))
        finally:
            release_load.set()
            cmd_queue.put(None)
            serve_thread.join(1.0)
            loader.stop()


if __name__ == "__main__":
    unittest.main()
