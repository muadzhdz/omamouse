import array
import collections
import ctypes
import errno
import json
import os
import random
import re
import select
import socket
import stat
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
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_TAKE_DURATION_S = 2.0
MAX_BANK_BYTES = 16 * 1024 * 1024
MAX_BANK_FILES = 128
DECODE_TIMEOUT_S = 5.0
BANK_DECODE_TIMEOUT_S = 15.0
FFMPEG_STDERR_CAP = 4096
DEFAULT_SOCKET = "/run/omamouse/events.sock"
MAX_RELAY_LINE = 4096
MAX_SHELL_LOG_LINE = 8192
MAX_PACKS = 128
MAX_SCAN_ENTRIES = 512

IN_NONBLOCK = 0x800
IN_CLOEXEC = 0x80000
IN_MODIFY = 0x00000002
IN_ATTRIB = 0x00000004
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
SHELL_LOCK_RE = re.compile(r"\bDEBUG qml: omarchy lock \S+ (.+)$")

PA_STREAM_PLAYBACK = 1
PA_SAMPLE_S16LE = 3
PA_NEG1 = 0xFFFFFFFF

SCROLL_EVENTS = frozenset(("scroll_up", "scroll_down"))
AUDIO_FORMAT_MAP = {
    ".wav": "wav",
    ".ogg": "ogg",
    ".opus": "ogg",
    ".flac": "flac",
    ".mp3": "mp3",
}
ALLOWED_FFMPEG_FORMATS = frozenset(("wav", "ogg", "flac", "mp3"))
VALID_POINTER_EVENTS = frozenset((
    "left_down",
    "left_up",
    "right_down",
    "right_up",
    "middle_down",
    "middle_up",
    "side_down",
    "side_up",
    "scroll_up",
    "scroll_down",
))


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
    if (
        not isinstance(name, str)
        or name == ""
        or len(name) > 255
        or name.startswith("/")
        or ".." in name
        or "\\" in name
        or ":" in name
        or "\x00" in name
    ):
        return False
    return os.path.splitext(name)[1].lower() in AUDIO_FORMAT_MAP


def detect_standalone_format(path, header):
    ext = os.path.splitext(path)[1].lower()
    fmt = AUDIO_FORMAT_MAP.get(ext)
    if fmt is None:
        raise DecodeError("unsupported audio format")
    if fmt == "wav":
        if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WAVE":
            return "wav"
    elif fmt == "ogg":
        if len(header) >= 4 and header[:4] == b"OggS":
            return "ogg"
    elif fmt == "flac":
        if len(header) >= 4 and header[:4] == b"fLaC":
            return "flac"
    elif fmt == "mp3":
        if (len(header) >= 3 and header[:3] == b"ID3") or (
            len(header) >= 2 and header[0] == 0xFF and (header[1] & 0xE0) == 0xE0
        ):
            return "mp3"
    raise DecodeError("unsupported audio format")


def _validate_and_prepare_audio_fd(fd, name, max_file_bytes=MAX_FILE_BYTES):
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        raise DecodeError("unreadable")
    if st.st_size > max_file_bytes:
        raise DecodeError("file too large")
    os.set_blocking(fd, True)
    header = os.pread(fd, 12, 0)
    return detect_standalone_format(name, header)


def _open_confined_audio_fd(dir_fd, filename, max_file_bytes=MAX_FILE_BYTES):
    if not safe_file(filename):
        raise DecodeError("invalid path")
    parts = filename.split("/")
    if len(parts) > 16 or any(p in ("", ".", "..") for p in parts):
        raise DecodeError("invalid path")
    cur_fd = dir_fd
    owned_cur = False
    try:
        for segment in parts[:-1]:
            try:
                next_fd = os.open(
                    segment,
                    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                    dir_fd=cur_fd,
                )
            except FileNotFoundError:
                raise DecodeError("no such file")
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise DecodeError("path escapes soundpack")
                raise DecodeError("unreadable")
            if owned_cur:
                try:
                    os.close(cur_fd)
                except OSError:
                    pass
            cur_fd = next_fd
            owned_cur = True
        leaf = parts[-1]
        try:
            fd = os.open(
                leaf,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                dir_fd=cur_fd,
            )
        except FileNotFoundError:
            raise DecodeError("no such file")
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise DecodeError("path escapes soundpack")
            raise DecodeError("unreadable")
    finally:
        if owned_cur:
            try:
                os.close(cur_fd)
            except OSError:
                pass
    try:
        fmt = _validate_and_prepare_audio_fd(fd, leaf, max_file_bytes=max_file_bytes)
        return fd, fmt
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def list_soundpacks(bundled_root, user_root, max_packs=MAX_PACKS, max_scan_entries=MAX_SCAN_ENTRIES):
    results = []
    seen = set()
    for root, scan_cap in ((bundled_root, max_packs), (user_root, max_scan_entries)):
        if len(results) >= max_packs:
            break
        if not root or not os.path.isdir(root):
            continue
        real_root = os.path.realpath(root)
        scanned = 0
        try:
            with os.scandir(root) as it:
                for entry in it:
                    if scanned >= scan_cap or len(results) >= max_packs:
                        break
                    scanned += 1
                    slug = entry.name
                    if not slug or ".." in slug or "/" in slug:
                        continue
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    cfg_path = os.path.join(entry.path, "config.json")
                    try:
                        if os.path.islink(cfg_path) or not os.path.isfile(cfg_path):
                            continue
                        real_cfg = os.path.realpath(cfg_path)
                        if os.path.commonpath([real_root, real_cfg]) != real_root:
                            continue
                    except (OSError, ValueError):
                        continue
                    if slug in seen:
                        results = [p for p in results if os.path.basename(os.path.dirname(p)) != slug]
                    seen.add(slug)
                    results.append(cfg_path)
        except OSError:
            continue
    return results[:max_packs]


def to_stereo(samples, channels):
    if channels == 2:
        return samples
    out = array.array("h", bytes(len(samples) * 4))
    out[0::2] = samples
    out[1::2] = samples
    return out


def decode_wav(source, rate, max_duration_s=MAX_TAKE_DURATION_S):
    max_frames = max(1, int(rate * max_duration_s))
    try:
        with wave.open(source, "rb") as w:
            if w.getsampwidth() != 2 or w.getframerate() != rate or w.getnchannels() not in (1, 2):
                return None
            channels = w.getnchannels()
            if w.getnframes() > max_frames:
                raise DecodeError("too long")
            raw = w.readframes(max_frames + 1)
            if len(raw) > max_frames * channels * 2:
                raise DecodeError("too long")
            samples = array.array("h", raw[: len(raw) // 2 * 2])
            if sys.byteorder != "little":
                samples.byteswap()
            return to_stereo(samples, channels)
    except (wave.Error, EOFError):
        return None


def _open_regular_audio_fd(path, max_file_bytes=MAX_FILE_BYTES):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except FileNotFoundError:
        raise DecodeError("no such file")
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise DecodeError("path escapes soundpack")
        raise DecodeError("unreadable")
    try:
        fmt = _validate_and_prepare_audio_fd(fd, path, max_file_bytes=max_file_bytes)
        return fd, fmt
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def decode_ffmpeg(
    path,
    rate,
    max_duration_s=MAX_TAKE_DURATION_S,
    timeout_s=DECODE_TIMEOUT_S,
    cancel_event=None,
    deadline=None,
    input_format=None,
    input_fd=None,
):
    now = time.monotonic()
    file_deadline = now + timeout_s
    end_time = min(file_deadline, deadline) if deadline is not None else file_deadline
    if cancel_event is not None and cancel_event.is_set():
        raise DecodeError("cancelled")
    if end_time <= now:
        raise DecodeError("decode timed out")

    owned_fd = input_fd is None
    if owned_fd:
        in_fd, detected = _open_regular_audio_fd(path)
        fmt = input_format or detected
    else:
        in_fd = input_fd
        fmt = input_format
    if fmt not in ALLOWED_FFMPEG_FORMATS:
        if owned_fd:
            try:
                os.close(in_fd)
            except OSError:
                pass
        raise DecodeError("unsupported audio format")

    max_pcm_bytes = max(4, int(rate * max_duration_s) * 4)
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-protocol_whitelist",
        "pipe",
        "-f",
        fmt,
        "-i",
        "pipe:0",
        "-vn",
        "-sn",
        "-dn",
        "-t",
        "%.3f" % (max_duration_s + 0.1),
        "-f",
        "s16le",
        "-ac",
        "2",
        "-ar",
        str(rate),
        "pipe:1",
    ]
    try:
        os.lseek(in_fd, 0, os.SEEK_SET)
        proc = subprocess.Popen(cmd, stdin=in_fd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        if owned_fd:
            try:
                os.close(in_fd)
            except OSError:
                pass
        raise DecodeError("ffmpeg not installed")
    except OSError:
        if owned_fd:
            try:
                os.close(in_fd)
            except OSError:
                pass
        raise DecodeError("unreadable")

    out = bytearray()
    err = bytearray()
    stdout_fd = proc.stdout.fileno()
    stderr_fd = proc.stderr.fileno()
    os.set_blocking(stdout_fd, False)
    os.set_blocking(stderr_fd, False)
    open_fds = [stdout_fd, stderr_fd]

    try:
        while open_fds:
            if cancel_event is not None and cancel_event.is_set():
                raise DecodeError("cancelled")
            remaining = end_time - time.monotonic()
            if remaining <= 0:
                raise DecodeError("decode timed out")
            readable, _, _ = select.select(open_fds, [], [], min(0.05, remaining))
            for fd in readable:
                try:
                    chunk = os.read(fd, 65536)
                except BlockingIOError:
                    continue
                if not chunk:
                    open_fds.remove(fd)
                    continue
                if fd == stdout_fd:
                    out.extend(chunk)
                    if len(out) > max_pcm_bytes:
                        raise DecodeError("too long")
                else:
                    if len(err) < FFMPEG_STDERR_CAP:
                        err.extend(chunk[: FFMPEG_STDERR_CAP - len(err)])
        remaining = max(0.05, end_time - time.monotonic())
        try:
            returncode = proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            raise DecodeError("decode timed out")
    finally:
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
        if owned_fd:
            try:
                os.close(in_fd)
            except OSError:
                pass

    if returncode != 0:
        detail = err.decode("utf-8", "replace").strip().splitlines()
        raise DecodeError(detail[-1] if detail else "ffmpeg exit %d" % returncode)
    samples = array.array("h", out[: len(out) // 2 * 2])
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def decode_file_fd(
    fd,
    fmt,
    path,
    rate,
    max_duration_s=MAX_TAKE_DURATION_S,
    timeout_s=DECODE_TIMEOUT_S,
    cancel_event=None,
    deadline=None,
):
    if cancel_event is not None and cancel_event.is_set():
        raise DecodeError("cancelled")
    samples = None
    if fmt == "wav":
        os.lseek(fd, 0, os.SEEK_SET)
        with os.fdopen(os.dup(fd), "rb") as wav_fp:
            samples = decode_wav(wav_fp, rate, max_duration_s=max_duration_s)
    if samples is None:
        samples = decode_ffmpeg(
            path,
            rate,
            max_duration_s=max_duration_s,
            timeout_s=timeout_s,
            cancel_event=cancel_event,
            deadline=deadline,
            input_format=fmt,
            input_fd=fd,
        )
    if len(samples) == 0:
        raise DecodeError("empty")
    return samples


def decode_file(
    path,
    rate,
    max_file_bytes=MAX_FILE_BYTES,
    max_duration_s=MAX_TAKE_DURATION_S,
    timeout_s=DECODE_TIMEOUT_S,
    cancel_event=None,
    deadline=None,
):
    if cancel_event is not None and cancel_event.is_set():
        raise DecodeError("cancelled")
    fd, fmt = _open_regular_audio_fd(path, max_file_bytes=max_file_bytes)
    try:
        return decode_file_fd(
            fd,
            fmt,
            path,
            rate,
            max_duration_s=max_duration_s,
            timeout_s=timeout_s,
            cancel_event=cancel_event,
            deadline=deadline,
        )
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def decode_sound_bank(
    directory,
    sound_map,
    rate,
    max_file_bytes=MAX_FILE_BYTES,
    max_duration_s=MAX_TAKE_DURATION_S,
    max_bank_bytes=MAX_BANK_BYTES,
    max_bank_files=MAX_BANK_FILES,
    file_timeout_s=DECODE_TIMEOUT_S,
    bank_timeout_s=BANK_DECODE_TIMEOUT_S,
    cancel_event=None,
):
    bank = {}
    failed = []
    cache = {}
    total_bytes = 0
    unique_files = 0
    deadline = time.monotonic() + bank_timeout_s
    try:
        pack_dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError:
        return {}, ["%s: unreadable" % str(directory)]
    try:
        for event_name, files in sound_map.items():
            if cancel_event is not None and cancel_event.is_set():
                return {}, []
            if not isinstance(event_name, str) or not isinstance(files, list):
                continue
            takes = []
            for filename in files:
                if cancel_event is not None and cancel_event.is_set():
                    return {}, []
                if not safe_file(filename):
                    failed.append("%s: invalid path" % str(filename))
                    continue
                if filename not in cache:
                    if unique_files >= max_bank_files:
                        cache[filename] = None
                        failed.append("%s: too many files" % filename)
                        continue
                    if time.monotonic() >= deadline:
                        cache[filename] = None
                        failed.append("%s: bank decode timed out" % filename)
                        continue
                    unique_files += 1
                    try:
                        fd, fmt = _open_confined_audio_fd(pack_dir_fd, filename, max_file_bytes=max_file_bytes)
                        try:
                            samples = decode_file_fd(
                                fd,
                                fmt,
                                filename,
                                rate,
                                max_duration_s=max_duration_s,
                                timeout_s=file_timeout_s,
                                cancel_event=cancel_event,
                                deadline=deadline,
                            )
                        finally:
                            try:
                                os.close(fd)
                            except OSError:
                                pass
                    except DecodeError as exc:
                        if cancel_event is not None and cancel_event.is_set():
                            return {}, []
                        cache[filename] = None
                        failed.append("%s: %s" % (filename, exc))
                    else:
                        pcm_bytes = len(samples) * 2
                        if total_bytes + pcm_bytes > max_bank_bytes:
                            cache[filename] = None
                            failed.append("%s: bank memory limit exceeded" % filename)
                        else:
                            total_bytes += pcm_bytes
                            cache[filename] = samples
                if cache[filename] is not None:
                    takes.append(cache[filename])
            if takes:
                bank[event_name] = takes
    finally:
        try:
            os.close(pack_dir_fd)
        except OSError:
            pass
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

    def install_bank(self, bank, cancel_event=None):
        with self.cond:
            self.bank = bank
            self.prewarm = bool(bank) and self.stream is None and not self.paused
            self.cond.notify_all()
            deadline = time.monotonic() + 1.0
            while self.prewarm and self.stream is None and not self.stopping and not self.paused:
                if cancel_event is not None and cancel_event.is_set():
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.cond.wait(min(0.05, remaining))
        return sum(len(v) for v in bank.values())

    def load(self, directory, sound_map, click_vol, scroll_vol, cancel_event=None):
        self.set_volumes(click_vol, scroll_vol)
        bank, failed = decode_sound_bank(directory, sound_map, self.rate, cancel_event=cancel_event)
        if cancel_event is not None and cancel_event.is_set():
            return 0, []
        total_takes = self.install_bank(bank, cancel_event=cancel_event)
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
                self.prewarm = False
                self.voices.clear()
            self.cond.notify_all()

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


class RelayClient:
    def __init__(self, mixer, emit, socket_path=DEFAULT_SOCKET):
        self.mixer = mixer
        self.emit = emit
        self.socket_path = socket_path
        self.lock = threading.Lock()
        self.stopping = False
        self.paused = False
        self.control_seq = 0
        self.lock_generation = 0
        self.force_rescan = threading.Event()
        self.last_report = None
        self.sock = None
        self.thread = threading.Thread(target=self.run, name="omamouse-relay", daemon=True)

    def start(self):
        self.thread.start()

    def _send_control(self, sock, payload):
        if sock is None:
            return
        try:
            sock.sendall(payload)
        except OSError:
            pass

    def _set_mixer_paused(self, paused):
        if hasattr(self.mixer, "set_paused"):
            self.mixer.set_paused(paused)

    def _valid_lock_gen(self, lock_gen):
        return isinstance(lock_gen, int) and not isinstance(lock_gen, bool) and lock_gen == self.lock_generation

    def get_lock_generation(self):
        with self.lock:
            return self.lock_generation

    def on_lock_transition(self):
        with self.lock:
            self.lock_generation += 1
            gen = self.lock_generation
            self.paused = True
            self._set_mixer_paused(True)
            self.control_seq += 1
            sock = self.sock
            self.sock = None
            if sock is not None:
                payload = (json.dumps({"cmd": "revoke", "seq": self.control_seq, "lock": True}) + "\n").encode("utf-8")
                self._send_control(sock, payload)
                try:
                    sock.close()
                except OSError:
                    pass
        self.force_rescan.set()
        return gen

    def grant_lease(self, lock_gen=None):
        with self.lock:
            if self.paused or self.stopping or self.sock is None or not self._valid_lock_gen(lock_gen):
                return False
            self.control_seq += 1
            payload = (json.dumps({"cmd": "lease", "unlocked": True, "seq": self.control_seq}) + "\n").encode("utf-8")
            self._send_control(self.sock, payload)
            return True

    def revoke_lease(self, lock=False):
        advanced = None
        with self.lock:
            if lock:
                if not self.paused or self.sock is not None:
                    self.lock_generation += 1
                    advanced = self.lock_generation
                self.paused = True
                self._set_mixer_paused(True)
            self.control_seq += 1
            sock = self.sock
            if lock:
                self.sock = None
            if sock is not None:
                payload = (json.dumps({"cmd": "revoke", "seq": self.control_seq, "lock": bool(lock)}) + "\n").encode("utf-8")
                self._send_control(sock, payload)
                if lock:
                    try:
                        sock.close()
                    except OSError:
                        pass
        if lock:
            self.force_rescan.set()
        return advanced

    def set_paused(self, paused, lock=False, lock_gen=None):
        next_paused = bool(paused)
        wake = False
        with self.lock:
            if not next_paused:
                if not self._valid_lock_gen(lock_gen):
                    return False
                was_paused = self.paused
                self.paused = False
                self._set_mixer_paused(False)
                wake = was_paused or self.sock is None
            else:
                if lock:
                    self.lock_generation += 1
                self.paused = True
                self._set_mixer_paused(True)
                self.control_seq += 1
                sock = self.sock
                self.sock = None
                if sock is not None:
                    payload = (json.dumps({"cmd": "revoke", "seq": self.control_seq, "lock": True}) + "\n").encode("utf-8")
                    self._send_control(sock, payload)
                    try:
                        sock.close()
                    except OSError:
                        pass
                wake = True
        if wake:
            self.force_rescan.set()
        return True

    def request_rescan(self):
        self.force_rescan.set()

    def stop(self):
        with self.lock:
            self.stopping = True
            self.control_seq += 1
            sock = self.sock
            self.sock = None
            if sock is not None:
                payload = (json.dumps({"cmd": "revoke", "seq": self.control_seq, "lock": True}) + "\n").encode("utf-8")
                self._send_control(sock, payload)
                try:
                    sock.close()
                except OSError:
                    pass
        self.force_rescan.set()

    def _emit_devices(self, count, names, permission_denied):
        report = (count, tuple(names), permission_denied)
        if report == self.last_report:
            return
        self.last_report = report
        self.emit({
            "evt": "devices",
            "count": count,
            "names": list(names),
            "permissionDenied": permission_denied,
        })

    def _handle_line(self, line):
        try:
            msg = json.loads(line)
        except (ValueError, TypeError):
            return
        if not isinstance(msg, dict):
            return
        evt = msg.get("evt")
        if evt == "pointer":
            name = msg.get("name")
            if isinstance(name, str) and name in VALID_POINTER_EVENTS:
                self.mixer.trigger(name, preview=False)
        elif evt == "devices":
            raw_names = msg.get("names")
            names = [str(n)[:128] for n in raw_names[:32]] if isinstance(raw_names, list) else []
            count = int(msg.get("count", len(names))) if isinstance(msg.get("count", 0), int) else len(names)
            self._emit_devices(max(0, count), names, msg.get("permissionDenied") is True)

    def _connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(1.0)
        try:
            sock.connect(self.socket_path)
            sock.setblocking(False)
            return sock
        except OSError:
            try:
                sock.close()
            except OSError:
                pass
            return None

    def run(self):
        while not self.stopping:
            self.force_rescan.clear()
            if self.paused:
                self.force_rescan.wait(0.5)
                continue
            sock = self._connect()
            if sock is None:
                if not self.paused:
                    self._emit_devices(0, [], True)
                self.force_rescan.wait(RESCAN_S)
                continue
            with self.lock:
                connected = not self.paused and not self.stopping
                gen = self.lock_generation
                if connected:
                    self.sock = sock
                    self.control_seq = 0
            if not connected:
                try:
                    sock.close()
                except OSError:
                    pass
                continue
            self.emit({"evt": "relayConnected", "lockGen": gen})
            buf = bytearray()
            try:
                while not self.stopping and not self.paused:
                    try:
                        readable, _, _ = select.select([sock], [], [], 0.25)
                    except (OSError, ValueError):
                        break
                    if not readable:
                        continue
                    try:
                        chunk = sock.recv(4096)
                    except BlockingIOError:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf.extend(chunk)
                    while b"\n" in buf:
                        idx = buf.index(b"\n")
                        raw_line = bytes(buf[:idx])
                        del buf[: idx + 1]
                        if len(raw_line) <= MAX_RELAY_LINE:
                            self._handle_line(raw_line.decode("utf-8", "replace"))
                    if len(buf) > MAX_RELAY_LINE:
                        buf.clear()
            finally:
                with self.lock:
                    if self.sock is sock:
                        self.sock = None
                    try:
                        sock.close()
                    except OSError:
                        pass
                if not self.stopping and not self.paused:
                    self._emit_devices(0, [], True)
                    self.force_rescan.wait(0.5)


class SoundLoader:
    def __init__(self, mixer, emit, decode_fn=None):
        self.mixer = mixer
        self.emit = emit
        self.decode_fn = decode_fn or decode_sound_bank
        self.cond = threading.Condition()
        self.pending = None
        self.cancel_event = threading.Event()
        self.busy = False
        self.stopping = False
        self.thread = threading.Thread(target=self._run, name="omamouse-loader", daemon=True)

    def start(self):
        self.thread.start()

    def submit(self, directory, sound_map, request=None):
        with self.cond:
            if self.stopping:
                return
            self.pending = (directory, sound_map, request)
            self.cancel_event.set()
            self.cond.notify_all()

    def wait_idle(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        with self.cond:
            while self.pending is not None or self.busy:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                    self.cond.wait(remaining)
                else:
                    self.cond.wait(0.05)
            return True

    def stop(self):
        with self.cond:
            self.stopping = True
            self.pending = None
            self.cancel_event.set()
            self.cond.notify_all()
        if self.thread.is_alive():
            self.thread.join(1.0)

    def _run(self):
        while True:
            with self.cond:
                while self.pending is None and not self.stopping:
                    self.busy = False
                    self.cond.notify_all()
                    self.cond.wait()
                if self.stopping:
                    self.busy = False
                    self.cond.notify_all()
                    return
                directory, sound_map, request = self.pending
                self.pending = None
                cancel = threading.Event()
                self.cancel_event = cancel
                self.busy = True

            bank, failed = self.decode_fn(directory, sound_map, self.mixer.rate, cancel_event=cancel)
            with self.cond:
                if self.stopping or cancel.is_set() or self.pending is not None:
                    continue

            count = self.mixer.install_bank(bank, cancel_event=cancel)
            with self.cond:
                if self.stopping or cancel.is_set() or self.pending is not None:
                    continue

            event = {"evt": "loaded", "dir": directory, "takes": count, "failed": failed}
            if request is not None:
                event["request"] = request
            self.emit(event)


def serve(lines, mixer, watcher, emit, loader=None):
    owned_loader = loader is None
    if owned_loader:
        loader = SoundLoader(mixer, emit)
        loader.start()
    try:
        for line in lines:
            try:
                msg = json.loads(line)
                cmd = msg["cmd"]
            except (ValueError, TypeError, KeyError):
                emit({"evt": "error", "msg": "bad command"})
                continue
            if cmd == "load" and isinstance(msg.get("dir"), str) and isinstance(msg.get("sounds"), dict):
                mixer.set_volumes(msg.get("clickVolume"), msg.get("scrollVolume"))
                loader.submit(msg["dir"], msg["sounds"], msg.get("request"))
            elif cmd == "volumes":
                mixer.set_volumes(msg.get("click"), msg.get("scroll"))
            elif cmd == "pause":
                paused = msg.get("value") is True
                if hasattr(watcher, "set_paused"):
                    watcher.set_paused(paused, lock=msg.get("locked") is True, lock_gen=msg.get("lockGen"))
                else:
                    mixer.set_paused(paused)
            elif cmd == "lease":
                if msg.get("unlocked") is True:
                    if hasattr(watcher, "grant_lease"):
                        watcher.grant_lease(lock_gen=msg.get("lockGen"))
                else:
                    if hasattr(watcher, "revoke_lease"):
                        advanced = watcher.revoke_lease(lock=msg.get("locked") is True)
                        if advanced is not None:
                            emit({"evt": "lockGen", "lockGen": advanced})
            elif cmd == "audition" and isinstance(msg.get("event"), str):
                mixer.trigger(msg["event"], preview=True)
            elif cmd == "cancelPreview":
                mixer.cancel_preview()
            elif cmd == "rescan":
                watcher.request_rescan()
            else:
                emit({"evt": "error", "msg": "bad command"})
    finally:
        if owned_loader:
            loader.stop()


def parse_shell_lock_line(line):
    match = SHELL_LOCK_RE.search(line)
    if not match:
        return None
    event = match.group(1).strip()
    if event.startswith(("lock-requested", "lock-pending:", "lock-stranded:", "session-locked=true", "secure=true")):
        return "locked"
    if event.startswith(("unlocked", "lock-denied:", "session-locked=false", "secure=false")):
        return "unlocked"
    return None


def resolve_shell_log_path(ppid=None, runtime_dir=None):
    pid = os.getppid() if ppid is None else ppid
    base = runtime_dir if runtime_dir is not None else (os.environ.get("XDG_RUNTIME_DIR") or ("/run/user/%d" % os.getuid()))
    if not base or pid <= 1:
        return None
    qs_root = os.path.realpath(os.path.join(base, "quickshell"))
    candidate = os.path.join(base, "quickshell", "by-pid", str(pid), "log.log")
    resolved = os.path.realpath(candidate)
    try:
        if os.path.commonpath([qs_root, resolved]) != qs_root:
            return None
    except ValueError:
        return None
    return resolved


def check_session_lock(run_fn=subprocess.run):
    try:
        comp = run_fn(
            ["omarchy-hyprland-session-locked"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=0.6,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 2
    if comp.returncode == 0:
        return 0
    if comp.returncode != 1:
        return 2
    try:
        shell_proc = run_fn(
            ["omarchy-shell", "lock", "isLocked"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=0.6,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 2
    if shell_proc.returncode != 0:
        return 2
    answer = shell_proc.stdout.decode("utf-8", "replace").strip().lower()
    if answer == "true":
        return 0
    if answer == "false":
        return 1
    return 2


def _load_inotify_libc():
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.inotify_init1.argtypes = [ctypes.c_int]
        libc.inotify_init1.restype = ctypes.c_int
        libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        libc.inotify_add_watch.restype = ctypes.c_int
        return libc
    except (OSError, AttributeError):
        return None


class ShellLockWatcher:
    def __init__(self, log_path_fn, on_lock, on_unlock):
        self.log_path_fn = log_path_fn
        self.on_lock = on_lock
        self.on_unlock = on_unlock
        self.stopping = False
        self.wake_r, self.wake_w = os.pipe()
        os.set_blocking(self.wake_r, False)
        os.set_blocking(self.wake_w, False)
        self.thread = threading.Thread(target=self._run, name="omamouse-lockwatch", daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stopping = True
        try:
            os.write(self.wake_w, b"x")
        except OSError:
            pass
        if self.thread.is_alive():
            self.thread.join(1.0)
        for fd in (self.wake_r, self.wake_w):
            try:
                os.close(fd)
            except OSError:
                pass

    def _dispatch(self, raw_line):
        state = parse_shell_lock_line(raw_line.decode("utf-8", "replace"))
        if state == "locked":
            self.on_lock()
        elif state == "unlocked":
            self.on_unlock()

    def _drain_fd(self, fd, buf):
        while not self.stopping:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                return False
            if not chunk:
                return True
            buf.extend(chunk)
            while b"\n" in buf:
                idx = buf.index(b"\n")
                raw_line = bytes(buf[:idx])
                del buf[: idx + 1]
                if len(raw_line) <= MAX_SHELL_LOG_LINE:
                    self._dispatch(raw_line)
            if len(buf) > MAX_SHELL_LOG_LINE:
                buf.clear()
        return True

    def _run(self):
        libc = _load_inotify_libc()
        mask = IN_MODIFY | IN_ATTRIB | IN_DELETE_SELF | IN_MOVE_SELF
        while not self.stopping:
            path = self.log_path_fn()
            if not path or not os.path.isfile(path):
                try:
                    r, _, _ = select.select([self.wake_r], [], [], 0.25)
                    if self.wake_r in r:
                        os.read(self.wake_r, 64)
                except (OSError, ValueError):
                    pass
                continue
            fd = -1
            ifd = -1
            try:
                fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
                st = os.fstat(fd)
                ino = st.st_ino
                os.lseek(fd, 0, os.SEEK_END)
                if libc is not None:
                    cand = libc.inotify_init1(IN_NONBLOCK | IN_CLOEXEC)
                    if cand >= 0:
                        wd = libc.inotify_add_watch(cand, path.encode("utf-8", "surrogateescape"), mask)
                        if wd >= 0:
                            ifd = cand
                        else:
                            os.close(cand)
                buf = bytearray()
                if not self._drain_fd(fd, buf):
                    continue
                while not self.stopping:
                    watch = [self.wake_r] + ([ifd] if ifd >= 0 else [])
                    timeout = 0.5 if ifd >= 0 else 0.1
                    try:
                        readable, _, _ = select.select(watch, [], [], timeout)
                    except (OSError, ValueError):
                        break
                    if self.wake_r in readable:
                        try:
                            os.read(self.wake_r, 64)
                        except OSError:
                            pass
                        break
                    if ifd >= 0 and ifd in readable:
                        try:
                            os.read(ifd, 4096)
                        except OSError:
                            pass
                    try:
                        cur_st = os.stat(path)
                    except OSError:
                        break
                    if cur_st.st_ino != ino:
                        break
                    try:
                        pos = os.lseek(fd, 0, os.SEEK_CUR)
                    except OSError:
                        break
                    if cur_st.st_size < pos:
                        os.lseek(fd, 0, os.SEEK_SET)
                        buf.clear()
                    if not self._drain_fd(fd, buf):
                        break
            except OSError:
                pass
            finally:
                if ifd >= 0:
                    try:
                        os.close(ifd)
                    except OSError:
                        pass
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) >= 3 and args[0] == "--list-packs":
        for cfg_path in list_soundpacks(args[1], args[2]):
            sys.stdout.write(cfg_path + "\n")
        sys.stdout.flush()
        return 0
    if len(args) >= 1 and args[0] == "--check-lock":
        return check_session_lock()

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
    relay = RelayClient(mixer, emit)
    loader = SoundLoader(mixer, emit)

    def on_shell_lock():
        gen = relay.on_lock_transition()
        emit({"evt": "shellLock", "locked": True, "lockGen": gen})

    def on_shell_unlock():
        emit({"evt": "shellLock", "locked": False, "lockGen": relay.get_lock_generation()})

    lock_watcher = ShellLockWatcher(resolve_shell_log_path, on_shell_lock, on_shell_unlock)
    relay.set_paused(True)
    mixer.start()
    relay.start()
    loader.start()
    lock_watcher.start()
    emit({"evt": "ready", "lockGen": relay.get_lock_generation()})
    try:
        serve(iter(sys.stdin.readline, ""), mixer, relay, emit, loader=loader)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    lock_watcher.stop()
    loader.stop()
    relay.stop()
    mixer.stop()
    relay.thread.join(1.0)
    mixer.thread.join(1.0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
