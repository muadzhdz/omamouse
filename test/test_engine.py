import array
import json
import os
import queue
import socket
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

    def _write_wav(self, path, rate, frames, channels=1):
        with wave.open(path, "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(b"\x00\x00" * frames * channels)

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
            os.symlink(outer, os.path.join(pack_dir, "linked_dir"))
            fifo_path = os.path.join(pack_dir, "stall.wav")
            os.mkfifo(fifo_path)
            sub_dir = os.path.join(pack_dir, "nested")
            os.makedirs(sub_dir)
            inside_wav = os.path.join(sub_dir, "ok.wav")
            self._write_wav(inside_wav, engine.DEFAULT_RATE, 480)

            t0 = time.monotonic()
            bank, failed = engine.decode_sound_bank(
                pack_dir,
                {"left_down": ["escape.wav", "linked_dir/secret.wav", "stall.wav", "nested/ok.wav"]},
                engine.DEFAULT_RATE,
            )
            self.assertLess(time.monotonic() - t0, 1.0)
            self.assertEqual(len(bank.get("left_down", [])), 1)
            self.assertTrue(any("escape.wav: path escapes soundpack" in item for item in failed))
            self.assertTrue(any("linked_dir/secret.wav: path escapes soundpack" in item for item in failed))
            self.assertTrue(any("stall.wav: unreadable" in item for item in failed))

            with self.assertRaisesRegex(engine.DecodeError, "unreadable"):
                engine.decode_file(fifo_path, engine.DEFAULT_RATE)

    def test_decode_ffmpeg_times_out_and_cancels_cleanly(self):
        real_popen = subprocess.Popen
        captured_cmds = []

        def spawn_sleeper(cmd, **kwargs):
            captured_cmds.append(list(cmd))
            return real_popen([sys.executable, "-c", "import time; time.sleep(10)"], stdout=kwargs.get("stdout"), stderr=kwargs.get("stderr"))

        with tempfile.TemporaryDirectory() as tmp:
            fake_ogg = os.path.join(tmp, "fake.ogg")
            with open(fake_ogg, "wb") as fp:
                fp.write(b"OggS" + b"\x00" * 32)

            with mock.patch.object(engine.subprocess, "Popen", side_effect=spawn_sleeper):
                t0 = time.monotonic()
                with self.assertRaisesRegex(engine.DecodeError, "decode timed out"):
                    engine.decode_ffmpeg(fake_ogg, engine.DEFAULT_RATE, timeout_s=0.15)
                self.assertLess(time.monotonic() - t0, 1.5)

                cancel = threading.Event()
                timer = threading.Timer(0.1, cancel.set)
                timer.start()
                try:
                    t1 = time.monotonic()
                    with self.assertRaisesRegex(engine.DecodeError, "cancelled"):
                        engine.decode_ffmpeg(fake_ogg, engine.DEFAULT_RATE, timeout_s=5.0, cancel_event=cancel)
                    self.assertLess(time.monotonic() - t1, 1.5)
                finally:
                    timer.cancel()

            self.assertGreaterEqual(len(captured_cmds), 2)
            cmd = captured_cmds[0]
            self.assertIn("-protocol_whitelist", cmd)
            self.assertEqual(cmd[cmd.index("-protocol_whitelist") + 1], "pipe")
            self.assertIn("-f", cmd)
            self.assertEqual(cmd[cmd.index("-f") + 1], "ogg")
            self.assertEqual(cmd[cmd.index("-i") + 1], "pipe:0")

    def test_decode_rejects_playlists_ffconcat_and_unsupported_extensions(self):
        with tempfile.TemporaryDirectory() as outer, tempfile.TemporaryDirectory() as pack_dir:
            secret = os.path.join(outer, "secret.wav")
            self._write_wav(secret, engine.DEFAULT_RATE, 480)

            disguised_concat = os.path.join(pack_dir, "evil.wav")
            with open(disguised_concat, "w", encoding="utf-8") as fp:
                fp.write(f"ffconcat version 1.0\nfile '{secret}'\n")

            disguised_hls = os.path.join(pack_dir, "evil.ogg")
            with open(disguised_hls, "w", encoding="utf-8") as fp:
                fp.write(f"#EXTM3U\n#EXTINF:1.0,\n{secret}\n")

            playlist = os.path.join(pack_dir, "list.m3u8")
            with open(playlist, "w", encoding="utf-8") as fp:
                fp.write(f"#EXTM3U\n{secret}\n")

            good = os.path.join(pack_dir, "good.wav")
            self._write_wav(good, engine.DEFAULT_RATE, 480)

            bank, failed = engine.decode_sound_bank(
                pack_dir,
                {"left_down": ["evil.wav", "evil.ogg", "list.m3u8", "concat:good.wav", "good.wav"]},
                engine.DEFAULT_RATE,
            )
            self.assertEqual(len(bank.get("left_down", [])), 1)
            self.assertTrue(any("evil.wav: unsupported audio format" in item for item in failed))
            self.assertTrue(any("evil.ogg: unsupported audio format" in item for item in failed))
            self.assertTrue(any("list.m3u8: invalid path" in item for item in failed))
            self.assertTrue(any("concat:good.wav: invalid path" in item for item in failed))

            with self.assertRaisesRegex(engine.DecodeError, "unsupported audio format"):
                engine.decode_ffmpeg(disguised_concat, engine.DEFAULT_RATE)

    def test_list_soundpacks_bounds_scan_and_rejects_symlinks(self):
        with tempfile.TemporaryDirectory() as bundled, tempfile.TemporaryDirectory() as user_root, tempfile.TemporaryDirectory() as outer:
            b_pack = os.path.join(bundled, "alpha")
            os.makedirs(b_pack)
            with open(os.path.join(b_pack, "config.json"), "w", encoding="utf-8") as fp:
                fp.write("{}")

            outside_cfg = os.path.join(outer, "config.json")
            with open(outside_cfg, "w", encoding="utf-8") as fp:
                fp.write("{}")
            link_pack = os.path.join(user_root, "linked")
            os.makedirs(link_pack)
            os.symlink(outside_cfg, os.path.join(link_pack, "config.json"))

            for idx in range(20):
                p = os.path.join(user_root, f"pack-{idx:02d}")
                os.makedirs(p)
                with open(os.path.join(p, "config.json"), "w", encoding="utf-8") as fp:
                    fp.write("{}")

            found = engine.list_soundpacks(bundled, user_root, max_packs=5, max_scan_entries=10)
            self.assertLessEqual(len(found), 5)
            self.assertTrue(any(p.endswith("/alpha/config.json") for p in found))
            self.assertFalse(any(p.endswith("/linked/config.json") for p in found))

    def test_relay_client_receives_pointer_events_and_device_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "events.sock")
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(sock_path)
            srv.listen(4)
            events = []
            triggered = []

            class StubMixer:
                def trigger(self, name, preview=False):
                    triggered.append((name, preview))

            client = engine.RelayClient(StubMixer(), events.append, socket_path=sock_path)
            client.start()
            try:
                srv.settimeout(2.0)
                conn, _ = srv.accept()
                with conn:
                    conn.sendall(b'{"evt":"devices","count":1,"names":["Mouse"],"permissionDenied":false}\n')
                    conn.sendall(b'{"evt":"pointer","name":"left_down"}\n')
                    conn.sendall(b'{"evt":"pointer","name":"bogus_event"}\n')
                    deadline = time.monotonic() + 2.0
                    while (not triggered or not events) and time.monotonic() < deadline:
                        time.sleep(0.01)
                self.assertEqual(triggered, [("left_down", False)])
                self.assertTrue(any(e.get("evt") == "devices" and e.get("count") == 1 for e in events))
            finally:
                client.stop()
                client.thread.join(1.0)
                srv.close()

    def test_relay_client_disconnects_while_paused_and_reconnects_without_cached_lease(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "events.sock")
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(sock_path)
            srv.listen(4)
            srv.settimeout(2.0)
            events = []

            class StubMixer:
                def trigger(self, name, preview=False):
                    return True

            client = engine.RelayClient(StubMixer(), events.append, socket_path=sock_path)
            client.start()
            try:
                conn1, _ = srv.accept()
                conn1.settimeout(2.0)
                deadline = time.monotonic() + 2.0
                while client.sock is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                client.grant_lease(lock_gen=0)
                lease_msg = json.loads(conn1.recv(1024).decode("utf-8").strip())
                self.assertEqual(lease_msg, {"cmd": "lease", "unlocked": True, "seq": 1})

                client.set_paused(True)
                raw = b""
                while True:
                    chunk = conn1.recv(1024)
                    if not chunk:
                        break
                    raw += chunk
                self.assertEqual(json.loads(raw.decode("utf-8").strip()), {"cmd": "revoke", "seq": 2, "lock": True})
                conn1.close()

                events.clear()
                self.assertTrue(client.set_paused(False, lock_gen=0))
                conn2, _ = srv.accept()
                conn2.settimeout(0.2)
                deadline = time.monotonic() + 2.0
                while not any(e.get("evt") == "relayConnected" for e in events) and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(any(e.get("evt") == "relayConnected" and e.get("lockGen") == 0 for e in events))
                with self.assertRaises(socket.timeout):
                    conn2.recv(1024)

                self.assertTrue(client.grant_lease(lock_gen=0))
                conn2.settimeout(2.0)
                fresh_lease = json.loads(conn2.recv(1024).decode("utf-8").strip())
                self.assertEqual(fresh_lease, {"cmd": "lease", "unlocked": True, "seq": 1})
                conn2.close()
            finally:
                client.stop()
                client.thread.join(1.0)
                srv.close()

    def test_pause_stays_responsive_during_slow_soundpack_load(self):
        events = []
        lib = FakePulse()
        mixer = engine.Mixer(lib, events.append)
        mixer.stream = engine.Stream(lib, engine.DEFAULT_RATE)
        relay = engine.RelayClient(mixer, events.append, socket_path="/nonexistent/omamouse.sock")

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
            args=(line_iter(), mixer, relay, events.append, loader),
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

    def test_parse_shell_lock_line_classifies_lock_and_unlock_transitions(self):
        self.assertEqual(
            engine.parse_shell_lock_line("2026-12-04 18:11:14.025 DEBUG qml: omarchy lock 2026-12-04T11:11:14.025Z lock-requested"),
            "locked",
        )
        self.assertEqual(
            engine.parse_shell_lock_line("2026-12-04 18:11:14.536 DEBUG qml: omarchy lock 2026-12-04T11:11:14.536Z session-locked=true"),
            "locked",
        )
        self.assertEqual(
            engine.parse_shell_lock_line("2026-12-04 18:11:14.585 DEBUG qml: omarchy lock 2026-12-04T11:11:14.585Z secure=true"),
            "locked",
        )
        self.assertEqual(
            engine.parse_shell_lock_line("2026-12-04 18:11:18.457 DEBUG qml: omarchy lock 2026-12-04T11:11:18.457Z unlocked"),
            "unlocked",
        )
        self.assertEqual(
            engine.parse_shell_lock_line("2026-12-04 18:11:18.456 DEBUG qml: omarchy lock 2026-12-04T11:11:18.456Z secure=false"),
            "unlocked",
        )
        self.assertIsNone(
            engine.parse_shell_lock_line("2026-12-04 18:11:18.456 DEBUG qml: omarchy lock 2026-12-04T11:11:18.456Z fingerprint-resume: streak=0")
        )
        self.assertIsNone(engine.parse_shell_lock_line("unrelated log line"))

    def test_check_session_lock_requires_both_compositor_and_shell_unlocked(self):
        def mk(rc, out=b""):
            return subprocess.CompletedProcess(args=[], returncode=rc, stdout=out, stderr=b"")

        self.assertEqual(engine.check_session_lock(run_fn=lambda cmd, **kw: mk(0)), 0)
        self.assertEqual(engine.check_session_lock(run_fn=lambda cmd, **kw: mk(2)), 2)

        def comp_open_shell_locked(cmd, **kw):
            return mk(1) if cmd[0] == "omarchy-hyprland-session-locked" else mk(0, b"true\n")

        self.assertEqual(engine.check_session_lock(run_fn=comp_open_shell_locked), 0)

        def both_open(cmd, **kw):
            return mk(1) if cmd[0] == "omarchy-hyprland-session-locked" else mk(0, b"false\n")

        self.assertEqual(engine.check_session_lock(run_fn=both_open), 1)

        def shell_err(cmd, **kw):
            return mk(1) if cmd[0] == "omarchy-hyprland-session-locked" else mk(1, b"")

        self.assertEqual(engine.check_session_lock(run_fn=shell_err), 2)

    def test_shell_lock_watcher_revokes_relay_immediately_via_inotify(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "log.log")
            with open(log_path, "w", encoding="utf-8") as fp:
                fp.write("2026-12-04 18:00:00.000 DEBUG qml: omarchy lock 2026-12-04T11:00:00.000Z unlocked\n")

            sock_path = os.path.join(tmp, "events.sock")
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(sock_path)
            srv.listen(4)
            srv.settimeout(2.0)

            events = []
            unlock_seen = threading.Event()
            lock_seen = threading.Event()

            class StubMixer:
                def __init__(self):
                    self.paused = False

                def set_paused(self, val):
                    self.paused = bool(val)

                def trigger(self, name, preview=False):
                    return True

            mixer = StubMixer()
            relay = engine.RelayClient(mixer, events.append, socket_path=sock_path)

            def on_lock():
                gen = relay.on_lock_transition()
                events.append({"evt": "shellLock", "locked": True, "lockGen": gen})
                lock_seen.set()

            def on_unlock():
                events.append({"evt": "shellLock", "locked": False, "lockGen": relay.get_lock_generation()})
                unlock_seen.set()

            watcher = engine.ShellLockWatcher(lambda: log_path, on_lock, on_unlock)
            relay.start()
            watcher.start()
            try:
                conn, _ = srv.accept()
                conn.settimeout(1.0)
                deadline = time.monotonic() + 2.0
                while relay.sock is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(relay.grant_lease(lock_gen=0))
                self.assertEqual(
                    json.loads(conn.recv(1024).decode("utf-8").strip()),
                    {"cmd": "lease", "unlocked": True, "seq": 1},
                )

                time.sleep(0.05)
                with open(log_path, "a", encoding="utf-8") as fp:
                    fp.write("2026-12-04 18:11:14.025 DEBUG qml: omarchy lock 2026-12-04T11:11:14.025Z lock-requested\n")
                    fp.flush()

                self.assertTrue(lock_seen.wait(1.0))
                raw = b""
                while True:
                    chunk = conn.recv(1024)
                    if not chunk:
                        break
                    raw += chunk
                self.assertEqual(json.loads(raw.decode("utf-8").strip()), {"cmd": "revoke", "seq": 2, "lock": True})
                self.assertTrue(mixer.paused)
                self.assertTrue(relay.paused)
                self.assertEqual(relay.get_lock_generation(), 1)
                self.assertFalse(relay.set_paused(False, lock_gen=0))
                self.assertTrue(mixer.paused)
                self.assertTrue(relay.paused)
                conn.close()

                with open(log_path, "a", encoding="utf-8") as fp:
                    fp.write("2026-12-04 18:11:18.457 DEBUG qml: omarchy lock 2026-12-04T11:11:18.457Z unlocked\n")
                    fp.flush()
                self.assertTrue(unlock_seen.wait(1.0))
                self.assertTrue(mixer.paused)
                self.assertTrue(relay.paused)
            finally:
                watcher.stop()
                relay.stop()
                relay.thread.join(1.0)
                srv.close()

    def test_relay_client_serializes_concurrent_grants_and_lock_revocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "events.sock")
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(sock_path)
            srv.listen(4)
            srv.settimeout(2.0)

            class StubMixer:
                def trigger(self, name, preview=False):
                    return True

            client = engine.RelayClient(StubMixer(), lambda _: None, socket_path=sock_path)
            client.start()
            try:
                conn, _ = srv.accept()
                conn.settimeout(2.0)
                deadline = time.monotonic() + 2.0
                while client.sock is None and time.monotonic() < deadline:
                    time.sleep(0.01)

                received = bytearray()

                def read_all():
                    while True:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        received.extend(chunk)

                reader = threading.Thread(target=read_all)
                reader.start()

                stop_grants = threading.Event()
                started = threading.Event()

                def spam_grants():
                    started.set()
                    for _ in range(500):
                        if stop_grants.is_set():
                            break
                        client.grant_lease(lock_gen=0)
                        time.sleep(0.0001)

                t = threading.Thread(target=spam_grants)
                t.start()
                self.assertTrue(started.wait(1.0))
                time.sleep(0.005)
                client.on_lock_transition()
                stop_grants.set()
                t.join(1.0)
                reader.join(2.0)
                conn.close()

                frames = [json.loads(line) for line in received.decode("utf-8").splitlines() if line.strip()]
                self.assertGreaterEqual(len(frames), 1)
                seqs = [f["seq"] for f in frames]
                self.assertEqual(seqs, list(range(1, len(frames) + 1)))
                self.assertEqual(frames[-1]["cmd"], "revoke")
                self.assertTrue(frames[-1]["lock"])
                for f in frames[:-1]:
                    self.assertEqual(f["cmd"], "lease")
            finally:
                client.stop()
                client.thread.join(1.0)
                srv.close()

    def test_stale_unpause_and_lease_rejected_after_lock_generation_advance(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "events.sock")
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(sock_path)
            srv.listen(4)
            srv.settimeout(0.2)

            events = []
            lib = FakePulse()
            mixer = engine.Mixer(lib, events.append)
            relay = engine.RelayClient(mixer, events.append, socket_path=sock_path)
            relay.set_paused(True)
            relay.start()
            try:
                gen = relay.on_lock_transition()
                self.assertEqual(gen, 1)

                stale_lines = [
                    json.dumps({"cmd": "pause", "value": False, "lockGen": 0}),
                    json.dumps({"cmd": "pause", "value": False}),
                    json.dumps({"cmd": "lease", "unlocked": True, "lockGen": 0}),
                    json.dumps({"cmd": "lease", "unlocked": True}),
                ]
                engine.serve(stale_lines, mixer, relay, events.append)
                self.assertTrue(mixer.paused)
                self.assertTrue(relay.paused)
                with self.assertRaises(socket.timeout):
                    srv.accept()

                fresh_unpause = [json.dumps({"cmd": "pause", "value": False, "lockGen": 1})]
                engine.serve(fresh_unpause, mixer, relay, events.append)
                self.assertFalse(mixer.paused)
                self.assertFalse(relay.paused)

                srv.settimeout(2.0)
                conn, _ = srv.accept()
                conn.settimeout(0.2)
                deadline = time.monotonic() + 2.0
                while relay.sock is None and time.monotonic() < deadline:
                    time.sleep(0.01)

                engine.serve([json.dumps({"cmd": "lease", "unlocked": True, "lockGen": 0})], mixer, relay, events.append)
                with self.assertRaises(socket.timeout):
                    conn.recv(1024)

                engine.serve([json.dumps({"cmd": "lease", "unlocked": True, "lockGen": 1})], mixer, relay, events.append)
                conn.settimeout(2.0)
                self.assertEqual(
                    json.loads(conn.recv(1024).decode("utf-8").strip()),
                    {"cmd": "lease", "unlocked": True, "seq": 1},
                )
                conn.close()
            finally:
                relay.stop()
                relay.thread.join(1.0)
                srv.close()

    def test_repeated_unpause_and_rescan_keep_relay_connection_stable(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "events.sock")
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(sock_path)
            srv.listen(4)
            srv.settimeout(2.0)

            events = []
            lib = FakePulse()
            mixer = engine.Mixer(lib, events.append)
            relay = engine.RelayClient(mixer, events.append, socket_path=sock_path)
            relay.start()
            try:
                conn, _ = srv.accept()
                conn.settimeout(2.0)
                deadline = time.monotonic() + 2.0
                while relay.sock is None and time.monotonic() < deadline:
                    time.sleep(0.01)

                engine.serve([json.dumps({"cmd": "lease", "unlocked": True, "lockGen": 0})], mixer, relay, events.append)
                self.assertEqual(
                    json.loads(conn.recv(1024).decode("utf-8").strip()),
                    {"cmd": "lease", "unlocked": True, "seq": 1},
                )

                events.clear()
                engine.serve(
                    [
                        json.dumps({"cmd": "pause", "value": False, "lockGen": 0}),
                        json.dumps({"cmd": "rescan"}),
                        json.dumps({"cmd": "pause", "value": False, "lockGen": 0}),
                        json.dumps({"cmd": "lease", "unlocked": True, "lockGen": 0}),
                    ],
                    mixer,
                    relay,
                    events.append,
                )
                self.assertEqual(
                    json.loads(conn.recv(1024).decode("utf-8").strip()),
                    {"cmd": "lease", "unlocked": True, "seq": 2},
                )
                srv.settimeout(0.2)
                with self.assertRaises(socket.timeout):
                    srv.accept()
                self.assertFalse(any(e.get("evt") == "devices" and e.get("permissionDenied") for e in events))
                conn.close()
            finally:
                relay.stop()
                relay.thread.join(1.0)
                srv.close()


if __name__ == "__main__":
    unittest.main()
