import array
import collections
import ctypes
import errno
import fcntl
import glob
import json
import os
import random
import select
import struct
import subprocess
import sys
import threading
import time
import wave
from itertools import repeat
from operator import add, mul

CHUNK_MS = 10
MAX_VOICES = 24
TICK_S = 2.0
RETRY_S = 1.0
RESCAN_S = 2.0
DEFAULT_RATE = 48000
SCROLL_MIN_GAP_S = 0.032
HI_RES_STEP = 120

PA_STREAM_PLAYBACK = 1
PA_SAMPLE_S16LE = 3
PA_NEG1 = 0xFFFFFFFF

EV_KEY = 0x01
EV_REL = 0x02
EV_ABS = 0x03

BTN_LEFT = 0x110
BTN_RIGHT = 0x111
BTN_MIDDLE = 0x112
BTN_SIDE = 0x113
BTN_EXTRA = 0x114
BTN_TOUCH = 0x14A
BTN_TOOL_DOUBLETAP = 0x14D
BTN_TOOL_TRIPLETAP = 0x14E

REL_HWHEEL = 0x06
REL_WHEEL = 0x08
REL_WHEEL_HI_RES = 0x0B
REL_HWHEEL_HI_RES = 0x0C

ABS_X = 0x00
ABS_Y = 0x01

ABSINFO_STRUCT = struct.Struct("iiiiii")
TAP_MAX_DURATION_S = 0.22
INPUT_EVENT_STRUCT = struct.Struct("llHHi")

SCROLL_EVENTS = frozenset(("scroll_up", "scroll_down"))
BUTTON_DOWN_MAP = {
    BTN_LEFT: "left_down",
    BTN_RIGHT: "right_down",
    BTN_MIDDLE: "middle_down",
    BTN_SIDE: "side_down",
    BTN_EXTRA: "side_down",
}
BUTTON_UP_MAP = {
    BTN_LEFT: "left_up",
    BTN_RIGHT: "right_up",
    BTN_MIDDLE: "middle_up",
    BTN_SIDE: "side_up",
    BTN_EXTRA: "side_up",
}


def ioc_read(nr, size):
    return (2 << 30) | (size << 16) | (0x45 << 8) | nr


def test_bit(buf, bit):
    byte_index = bit // 8
    if byte_index >= len(buf):
        return False
    return bool((buf[byte_index] >> (bit % 8)) & 1)


def probe_evdev_device(path):
    fd = -1
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        ev_bits = bytearray(4)
        fcntl.ioctl(fd, ioc_read(0x20, len(ev_bits)), ev_bits)
        has_key = test_bit(ev_bits, EV_KEY)
        has_rel = test_bit(ev_bits, EV_REL)
        has_abs = test_bit(ev_bits, EV_ABS)

        is_pointer = False
        has_rel_wheel = False
        has_hi_res_wheel = False
        is_touchpad = False

        if has_key:
            key_bits = bytearray(96)
            fcntl.ioctl(fd, ioc_read(0x20 + EV_KEY, len(key_bits)), key_bits)
            if test_bit(key_bits, BTN_LEFT) or test_bit(key_bits, BTN_RIGHT):
                is_pointer = True
            if has_abs and test_bit(key_bits, BTN_TOUCH) and test_bit(key_bits, BTN_TOOL_DOUBLETAP):
                is_touchpad = True
                is_pointer = True

        if has_rel:
            rel_bits = bytearray(4)
            fcntl.ioctl(fd, ioc_read(0x20 + EV_REL, len(rel_bits)), rel_bits)
            if test_bit(rel_bits, REL_WHEEL):
                has_rel_wheel = True
                is_pointer = True
            if test_bit(rel_bits, REL_WHEEL_HI_RES):
                has_hi_res_wheel = True
                is_pointer = True

        if not is_pointer:
            os.close(fd)
            return None, False

        abs_x_span = 1000
        abs_y_span = 1000
        if is_touchpad:
            for axis, attr_name in ((ABS_X, "x"), (ABS_Y, "y")):
                abs_buf = bytearray(ABSINFO_STRUCT.size)
                try:
                    fcntl.ioctl(fd, ioc_read(0x40 + axis, len(abs_buf)), abs_buf)
                    _, amin, amax, _, _, _ = ABSINFO_STRUCT.unpack(abs_buf)
                    span = max(100, amax - amin)
                    if attr_name == "x":
                        abs_x_span = span
                    else:
                        abs_y_span = span
                except OSError:
                    pass

        name_buf = bytearray(128)
        try:
            fcntl.ioctl(fd, ioc_read(0x06, len(name_buf)), name_buf)
            name = bytes(name_buf).split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
        except OSError:
            name = os.path.basename(path)

        return {
            "path": path,
            "fd": fd,
            "name": name or os.path.basename(path),
            "has_rel_wheel": has_rel_wheel,
            "has_hi_res_wheel": has_hi_res_wheel,
            "hi_res_accum": 0,
            "hi_res_h_accum": 0,
            "is_touchpad": is_touchpad,
            "tp_scroll_step": max(24, abs_y_span // 20),
            "tp_tap_max_move": max(12, min(abs_x_span, abs_y_span) // 25),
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
        }, False
    except OSError as exc:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        denied = exc.errno in (errno.EACCES, errno.EPERM)
        return None, denied


class SampleSpec(ctypes.Structure):
    _fields_ = [("format", ctypes.c_int), ("rate", ctypes.c_uint32), ("channels", ctypes.c_uint8)]


class BufAttr(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint32) for name in ("maxlength", "tlength", "prebuf", "minreq", "fragsize")]


def load_pulse():
    lib = ctypes.CDLL("libpulse-simple.so.0")
    lib.pa_simple_new.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.POINTER(SampleSpec),
        ctypes.c_void_p,
        ctypes.POINTER(BufAttr),
        ctypes.POINTER(ctypes.c_int),
    ]
    lib.pa_simple_new.restype = ctypes.c_void_p
    lib.pa_simple_write.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_int),
    ]
    lib.pa_simple_write.restype = ctypes.c_int
    lib.pa_simple_free.argtypes = [ctypes.c_void_p]
    lib.pa_simple_free.restype = None
    lib.pa_strerror.argtypes = [ctypes.c_int]
    lib.pa_strerror.restype = ctypes.c_char_p
    return lib


class PulseError(RuntimeError):
    pass


class Stream:
    def __init__(self, lib, rate):
        self.lib = lib
        self.rate = rate
        spec = SampleSpec(PA_SAMPLE_S16LE, rate, 2)
        frame = 4
        ms = rate * frame // 1000
        attr = BufAttr(PA_NEG1, 20 * ms, 10 * ms, 10 * ms, PA_NEG1)
        err = ctypes.c_int()
        self.handle = lib.pa_simple_new(
            None,
            b"OmaMouse",
            PA_STREAM_PLAYBACK,
            None,
            b"mouse",
            ctypes.byref(spec),
            None,
            ctypes.byref(attr),
            ctypes.byref(err),
        )
        if not self.handle:
            raise PulseError("pulse: " + self._strerror(err.value))

    def _strerror(self, code):
        text = self.lib.pa_strerror(code)
        return text.decode("utf-8", "replace") if text else "error %d" % code

    def write(self, data):
        err = ctypes.c_int()
        if self.lib.pa_simple_write(self.handle, data, len(data), ctypes.byref(err)) < 0:
            raise PulseError("pulse: " + self._strerror(err.value))

    def close(self):
        if self.handle:
            self.lib.pa_simple_free(self.handle)
            self.handle = None


class DecodeError(Exception):
    pass


def safe_file(name):
    return isinstance(name, str) and name != "" and not name.startswith("/") and ".." not in name


def to_stereo(samples, channels):
    if channels == 2:
        return samples
    out = array.array("h", bytes(len(samples) * 4))
    out[0::2] = samples
    out[1::2] = samples
    return out


def decode_wav(path, rate):
    try:
        with wave.open(path, "rb") as w:
            if w.getsampwidth() != 2 or w.getframerate() != rate or w.getnchannels() not in (1, 2):
                return None
            samples = array.array("h", w.readframes(w.getnframes()))
            if sys.byteorder != "little":
                samples.byteswap()
            return to_stereo(samples, w.getnchannels())
    except (wave.Error, EOFError):
        return None


def decode_ffmpeg(path, rate):
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-i", path, "-f", "s16le", "-ac", "2", "-ar", str(rate), "-"]
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, check=False)
    except FileNotFoundError:
        raise DecodeError("ffmpeg not installed")
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise DecodeError(detail[-1] if detail else "ffmpeg exit %d" % proc.returncode)
    samples = array.array("h", proc.stdout[: len(proc.stdout) // 2 * 2])
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def decode_file(path, rate):
    if not os.path.isfile(path):
        raise DecodeError("no such file")
    samples = decode_wav(path, rate) if path.lower().endswith(".wav") else None
    if samples is None:
        samples = decode_ffmpeg(path, rate)
    if len(samples) == 0:
        raise DecodeError("empty")
    return samples


def decode_sound_bank(directory, sound_map, rate):
    bank = {}
    failed = []
    cache = {}
    for event_name, files in sound_map.items():
        if not isinstance(event_name, str) or not isinstance(files, list):
            continue
        takes = []
        for filename in files:
            if not safe_file(filename):
                failed.append("%s: invalid path" % str(filename))
                continue
            if filename not in cache:
                try:
                    cache[filename] = decode_file(os.path.join(directory, filename), rate)
                except DecodeError as exc:
                    cache[filename] = None
                    failed.append("%s: %s" % (filename, exc))
            if cache[filename] is not None:
                takes.append(cache[filename])
        if takes:
            bank[event_name] = takes
    return bank, failed


class Voice:
    __slots__ = ("samples", "pos", "gain", "preview")

    def __init__(self, samples, gain, preview):
        self.samples = samples
        self.pos = 0
        self.gain = gain
        self.preview = preview


class Mixer:
    def __init__(self, lib, emit):
        self.lib = lib
        self.emit = emit
        self.cond = threading.Condition()
        self.voices = collections.deque()
        self.bank = {}
        self.rate = DEFAULT_RATE
        self.click_gain = 0.85
        self.scroll_gain = 0.65
        self.paused = False
        self.stream = None
        self.prewarm = False
        self.last_fail = -RETRY_S
        self.stopping = False
        self.rng = random.Random()
        self.last_scroll_time = 0.0
        self.chunk_samples = self.rate * CHUNK_MS // 1000 * 2
        self.silence = bytes(self.chunk_samples * 2)
        self.thread = threading.Thread(target=self.run, name="omamouse-mixer", daemon=True)

    def start(self):
        self.thread.start()

    def load(self, directory, sound_map, click_vol, scroll_vol):
        bank, failed = decode_sound_bank(directory, sound_map, self.rate)
        with self.cond:
            self.bank = bank
            self._set_volumes_locked(click_vol, scroll_vol)
            self.prewarm = bool(bank) and self.stream is None
            self.cond.notify_all()
            while self.prewarm and self.stream is None and not self.stopping:
                self.cond.wait(1.0)
        total_takes = sum(len(v) for v in bank.values())
        return total_takes, failed

    def _clamp_gain(self, value, fallback):
        try:
            v = float(value)
        except (TypeError, ValueError):
            return fallback
        if v != v:
            return fallback
        return max(0.0, min(100.0, v)) / 100.0

    def _set_volumes_locked(self, click_vol, scroll_vol):
        if click_vol is not None:
            self.click_gain = self._clamp_gain(click_vol, self.click_gain)
        if scroll_vol is not None:
            self.scroll_gain = self._clamp_gain(scroll_vol, self.scroll_gain)

    def set_volumes(self, click_vol, scroll_vol):
        with self.cond:
            self._set_volumes_locked(click_vol, scroll_vol)

    def set_paused(self, paused):
        with self.cond:
            self.paused = bool(paused)
            if self.paused:
                self.voices.clear()

    def trigger(self, event_name, preview=False):
        now = time.monotonic()
        with self.cond:
            if not preview and self.paused:
                return False
            if not preview and event_name in SCROLL_EVENTS:
                if now - self.last_scroll_time < SCROLL_MIN_GAP_S:
                    return False
                self.last_scroll_time = now
            takes = self.bank.get(event_name)
            if not takes:
                if event_name == "side_down":
                    takes = self.bank.get("left_down")
                elif event_name == "middle_down":
                    takes = self.bank.get("right_down") or self.bank.get("left_down")
                elif event_name == "scroll_down":
                    takes = self.bank.get("scroll_up")
                elif event_name == "scroll_up":
                    takes = self.bank.get("scroll_down")
            if not takes:
                return False
            base_gain = self.scroll_gain if event_name in SCROLL_EVENTS else self.click_gain
            if base_gain <= 0.0:
                return False
            if self.stream is None and now - self.last_fail < RETRY_S:
                return False
            samples = self.rng.choice(takes)
            organic_gain = base_gain * self.rng.uniform(0.95, 1.03)
            if len(self.voices) >= MAX_VOICES:
                self.voices.popleft()
            self.voices.append(Voice(samples, min(1.05, organic_gain), preview))
            self.cond.notify()
            return True

    def cancel_preview(self):
        with self.cond:
            self.voices = collections.deque(v for v in self.voices if not v.preview)

    def stop(self):
        with self.cond:
            self.stopping = True
            self.cond.notify()

    def mix(self):
        n = self.chunk_samples
        acc = None
        for voice in self.voices:
            seg = voice.samples[voice.pos : voice.pos + n]
            voice.pos += n
            if len(seg) < n:
                seg = seg + array.array("h", bytes((n - len(seg)) * 2))
            if voice.gain != 1.0:
                scaled = array.array("i", map(int, map(mul, seg, repeat(voice.gain))))
            else:
                scaled = seg
            acc = scaled if acc is None else array.array("i", map(add, acc, scaled))
        while self.voices and self.voices[0].pos >= len(self.voices[0].samples):
            self.voices.popleft()
        if acc is None:
            return self.silence
        if isinstance(acc, array.array) and acc.typecode == "h" and sys.byteorder == "little":
            return acc.tobytes()
        out = array.array("h", map(min, map(max, acc, repeat(-32768)), repeat(32767)))
        if sys.byteorder != "little":
            out.byteswap()
        return out.tobytes()

    def _close_stream(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None

    def _fail(self, error):
        self._close_stream()
        self.voices.clear()
        self.last_fail = time.monotonic()
        self.emit({"evt": "error", "msg": str(error)})
        self.cond.notify_all()

    def _open_stream(self):
        try:
            self.stream = Stream(self.lib, self.rate)
        except PulseError as exc:
            self.prewarm = False
            self._fail(exc)
            return False
        self.prewarm = False
        self.cond.notify_all()
        return True

    def run(self):
        next_tick = time.monotonic() + TICK_S
        while True:
            with self.cond:
                while not self.voices and not self.stopping:
                    now = time.monotonic()
                    if now >= next_tick:
                        self.emit({"evt": "tick"})
                        next_tick = now + TICK_S
                    if self.stream is None and self.prewarm:
                        self._open_stream()
                        continue
                    self.cond.wait(max(0.05, next_tick - now))
                if self.stopping and not self.voices:
                    self._close_stream()
                    return
                if self.stream is None:
                    if not self._open_stream():
                        continue
                chunk = self.mix()
                tail = not self.voices
                stream = self.stream
                silence = self.silence
            try:
                stream.write(chunk)
                if tail:
                    stream.write(silence)
            except PulseError as exc:
                with self.cond:
                    if self.stream is stream:
                        self._fail(exc)
                continue
            now = time.monotonic()
            if now >= next_tick:
                self.emit({"evt": "tick"})
                next_tick = now + TICK_S


class EvdevWatcher:
    def __init__(self, mixer, emit):
        self.mixer = mixer
        self.emit = emit
        self.devices = {}
        self.ignored_paths = set()
        self.stopping = False
        self.force_rescan = threading.Event()
        self.last_report = None
        self.thread = threading.Thread(target=self.run, name="omamouse-evdev", daemon=True)

    def start(self):
        self.thread.start()

    def request_rescan(self):
        self.ignored_paths.clear()
        self.force_rescan.set()

    def stop(self):
        self.stopping = True
        self.force_rescan.set()

    def _close_all(self):
        for dev in list(self.devices.values()):
            try:
                os.close(dev["fd"])
            except OSError:
                pass
        self.devices.clear()

    def _scan(self):
        paths = sorted(glob.glob("/dev/input/event*"))
        existing = set(self.devices.keys())
        current_paths = set(paths)

        for removed in existing - current_paths:
            dev = self.devices.pop(removed)
            try:
                os.close(dev["fd"])
            except OSError:
                pass
        self.ignored_paths.intersection_update(current_paths)

        any_denied = False
        for path in paths:
            if path in self.devices or path in self.ignored_paths:
                continue
            dev, denied = probe_evdev_device(path)
            if denied:
                any_denied = True
            elif dev is not None:
                self.devices[path] = dev
            else:
                self.ignored_paths.add(path)

        names = sorted(d["name"] for d in self.devices.values())
        permission_denied = any_denied and len(self.devices) == 0
        report = (len(names), tuple(names), permission_denied)
        if report != self.last_report:
            self.last_report = report
            self.emit({
                "evt": "devices",
                "count": len(names),
                "names": names,
                "permissionDenied": permission_denied,
            })

    def _handle_event(self, dev, ev_type, code, value, now=None):
        if ev_type == EV_KEY:
            if dev.get("is_touchpad"):
                if code == BTN_TOUCH:
                    ts = time.monotonic() if now is None else now
                    if value == 1:
                        dev["tp_touching"] = True
                        dev["tp_touch_time"] = ts
                        dev["tp_had_double"] = dev["tp_double"]
                        dev["tp_had_triple"] = dev["tp_triple"]
                        dev["tp_had_click"] = False
                        dev["tp_start_x"] = None
                        dev["tp_start_y"] = None
                        dev["tp_last_x"] = None
                        dev["tp_last_y"] = None
                        dev["tp_max_dist"] = 0
                        dev["tp_scroll_accum"] = 0
                    elif value == 0:
                        if (
                            dev["tp_touching"]
                            and not dev["tp_had_click"]
                            and not dev["tp_had_triple"]
                            and (ts - dev["tp_touch_time"]) <= TAP_MAX_DURATION_S
                            and dev["tp_max_dist"] <= dev["tp_tap_max_move"]
                        ):
                            self.mixer.trigger("right_down" if dev["tp_had_double"] else "left_down", preview=False)
                        dev["tp_touching"] = False
                        dev["tp_scroll_accum"] = 0
                    return
                if code == BTN_TOOL_DOUBLETAP:
                    dev["tp_double"] = value == 1
                    if value == 1:
                        dev["tp_had_double"] = True
                        dev["tp_last_y"] = None
                        dev["tp_scroll_accum"] = 0
                    return
                if code == BTN_TOOL_TRIPLETAP:
                    dev["tp_triple"] = value == 1
                    if value == 1:
                        dev["tp_had_triple"] = True
                    return
                if code in (BTN_LEFT, BTN_RIGHT, BTN_MIDDLE) and value == 1:
                    dev["tp_had_click"] = True
            if value == 1 and code in BUTTON_DOWN_MAP:
                self.mixer.trigger(BUTTON_DOWN_MAP[code], preview=False)
            elif value == 0 and code in BUTTON_UP_MAP:
                self.mixer.trigger(BUTTON_UP_MAP[code], preview=False)
        elif ev_type == EV_REL:
            if code == REL_WHEEL and value != 0:
                self.mixer.trigger("scroll_up" if value > 0 else "scroll_down", preview=False)
            elif code == REL_HWHEEL and value != 0:
                self.mixer.trigger("scroll_up" if value > 0 else "scroll_down", preview=False)
            elif code == REL_WHEEL_HI_RES and not dev["has_rel_wheel"] and value != 0:
                dev["hi_res_accum"] += value
                if abs(dev["hi_res_accum"]) >= HI_RES_STEP:
                    direction = "scroll_up" if dev["hi_res_accum"] > 0 else "scroll_down"
                    dev["hi_res_accum"] = 0
                    self.mixer.trigger(direction, preview=False)
            elif code == REL_HWHEEL_HI_RES and not dev["has_rel_wheel"] and value != 0:
                dev["hi_res_h_accum"] += value
                if abs(dev["hi_res_h_accum"]) >= HI_RES_STEP:
                    direction = "scroll_up" if dev["hi_res_h_accum"] > 0 else "scroll_down"
                    dev["hi_res_h_accum"] = 0
                    self.mixer.trigger(direction, preview=False)
        elif ev_type == EV_ABS and dev.get("is_touchpad"):
            if code == ABS_X:
                if dev["tp_start_x"] is None:
                    dev["tp_start_x"] = value
                dev["tp_last_x"] = value
                if dev["tp_start_x"] is not None:
                    dev["tp_max_dist"] = max(dev["tp_max_dist"], abs(value - dev["tp_start_x"]))
            elif code == ABS_Y:
                if dev["tp_start_y"] is None:
                    dev["tp_start_y"] = value
                prev_y = dev["tp_last_y"]
                dev["tp_last_y"] = value
                if dev["tp_start_y"] is not None:
                    dev["tp_max_dist"] = max(dev["tp_max_dist"], abs(value - dev["tp_start_y"]))
                if dev["tp_double"] and not dev["tp_triple"] and prev_y is not None:
                    dev["tp_scroll_accum"] += value - prev_y
                    step = dev["tp_scroll_step"]
                    if abs(dev["tp_scroll_accum"]) >= step:
                        direction = "scroll_up" if dev["tp_scroll_accum"] < 0 else "scroll_down"
                        dev["tp_scroll_accum"] = 0
                        self.mixer.trigger(direction, preview=False)

    def run(self):
        self._scan()
        next_scan = time.monotonic() + RESCAN_S
        event_size = INPUT_EVENT_STRUCT.size
        while not self.stopping:
            now = time.monotonic()
            if self.force_rescan.is_set() or now >= next_scan:
                self.force_rescan.clear()
                self._scan()
                next_scan = time.monotonic() + RESCAN_S

            if not self.devices:
                self.force_rescan.wait(0.5)
                continue

            fd_map = {dev["fd"]: dev for dev in self.devices.values()}
            try:
                readable, _, _ = select.select(list(fd_map.keys()), [], [], 0.25)
            except (OSError, ValueError):
                self.force_rescan.set()
                continue

            for fd in readable:
                dev = fd_map.get(fd)
                if dev is None:
                    continue
                try:
                    raw = os.read(fd, event_size * 256)
                except BlockingIOError:
                    continue
                except OSError:
                    path = dev["path"]
                    self.devices.pop(path, None)
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    self.force_rescan.set()
                    continue
                if not raw:
                    continue
                offset = 0
                limit = len(raw) - (len(raw) % event_size)
                is_tp = dev.get("is_touchpad")
                while offset < limit:
                    _, _, ev_type, code, value = INPUT_EVENT_STRUCT.unpack_from(raw, offset)
                    offset += event_size
                    if ev_type == 0:
                        continue
                    if ev_type == EV_REL and code < REL_HWHEEL:
                        continue
                    if ev_type == EV_ABS and (not is_tp or code > ABS_Y):
                        continue
                    self._handle_event(dev, ev_type, code, value)
        self._close_all()


def serve(lines, mixer, watcher, emit):
    for line in lines:
        try:
            msg = json.loads(line)
            cmd = msg["cmd"]
        except (ValueError, TypeError, KeyError):
            emit({"evt": "error", "msg": "bad command"})
            continue
        if cmd == "load" and isinstance(msg.get("dir"), str) and isinstance(msg.get("sounds"), dict):
            count, failed = mixer.load(
                msg["dir"],
                msg["sounds"],
                msg.get("clickVolume"),
                msg.get("scrollVolume"),
            )
            event = {"evt": "loaded", "dir": msg["dir"], "takes": count, "failed": failed}
            if "request" in msg:
                event["request"] = msg["request"]
            emit(event)
        elif cmd == "volumes":
            mixer.set_volumes(msg.get("click"), msg.get("scroll"))
        elif cmd == "pause":
            mixer.set_paused(msg.get("value") is True)
        elif cmd == "audition" and isinstance(msg.get("event"), str):
            mixer.trigger(msg["event"], preview=True)
        elif cmd == "cancelPreview":
            mixer.cancel_preview()
        elif cmd == "rescan":
            watcher.request_rescan()
        else:
            emit({"evt": "error", "msg": "bad command"})


def main():
    try:
        lib = load_pulse()
    except OSError as exc:
        sys.stderr.write("libpulse-simple.so.0 unavailable: %s\n" % exc)
        sys.stderr.flush()
        return 3

    out_lock = threading.Lock()

    def emit(event):
        with out_lock:
            sys.stdout.write(json.dumps(event) + "\n")
            sys.stdout.flush()

    mixer = Mixer(lib, emit)
    watcher = EvdevWatcher(mixer, emit)
    mixer.start()
    watcher.start()
    emit({"evt": "ready"})
    try:
        serve(iter(sys.stdin.readline, ""), mixer, watcher, emit)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    watcher.stop()
    mixer.stop()
    watcher.thread.join(1.0)
    mixer.thread.join(1.0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
