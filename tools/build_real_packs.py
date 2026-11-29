import argparse
import array
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import wave

SAMPLE_RATE = 48000


def decode_audio(path, filters=None):
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-i", path]
    if filters:
        cmd.extend(["-af", filters])
    cmd.extend(["-f", "s16le", "-ac", "2", "-ar", str(SAMPLE_RATE), "-"])
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, check=True)
    raw = proc.stdout[: len(proc.stdout) // 4 * 4]
    samples = array.array("h")
    samples.frombytes(raw)
    return samples


def slice_ms(samples, start_ms, dur_ms):
    total_frames = len(samples) // 2
    s = max(0, min(total_frames, int(round(start_ms * SAMPLE_RATE / 1000.0))))
    e = max(s, min(total_frames, int(round((start_ms + dur_ms) * SAMPLE_RATE / 1000.0))))
    return samples[s * 2 : e * 2]


def trim_and_shape(samples, target_peak, max_ms=140.0, fade_out_ms=8.0, pan=0.0, min_ms=28.0):
    frames = len(samples) // 2
    if frames == 0:
        return array.array("h")
    peak = 0
    for i in range(0, len(samples), 2):
        amp = max(abs(samples[i]), abs(samples[i + 1]))
        if amp > peak:
            peak = amp
    if peak < 15:
        return array.array("h")

    onset_thresh = max(10, int(peak * 0.045))
    onset = 0
    for f in range(frames):
        amp = max(abs(samples[f * 2]), abs(samples[f * 2 + 1]))
        if amp >= onset_thresh:
            onset = f
            break

    pre_roll = int(1.5 * SAMPLE_RATE / 1000.0)
    start_f = max(0, onset - pre_roll)
    max_frames = int(max_ms * SAMPLE_RATE / 1000.0)
    end_f = min(frames, start_f + max_frames)

    tail_thresh = max(8, int(peak * 0.012))
    min_tail = int(min_ms * SAMPLE_RATE / 1000.0)
    last_active = min(end_f, start_f + min_tail)
    for f in range(end_f - 1, start_f, -1):
        amp = max(abs(samples[f * 2]), abs(samples[f * 2 + 1]))
        if amp >= tail_thresh:
            last_active = min(end_f, max(start_f + min_tail, f + int(10.0 * SAMPLE_RATE / 1000.0)))
            break

    clipped = samples[start_f * 2 : last_active * 2]
    out_frames = len(clipped) // 2
    if out_frames == 0:
        return array.array("h")

    floats_l = [clipped[i * 2] / 32768.0 for i in range(out_frames)]
    floats_r = [clipped[i * 2 + 1] / 32768.0 for i in range(out_frames)]

    fade_in = min(out_frames, int(0.6 * SAMPLE_RATE / 1000.0))
    for i in range(fade_in):
        g = i / max(1, fade_in)
        floats_l[i] *= g
        floats_r[i] *= g

    fade_out = min(out_frames, int(fade_out_ms * SAMPLE_RATE / 1000.0))
    for i in range(fade_out):
        g = (i / max(1, fade_out)) ** 1.4
        idx = out_frames - 1 - i
        floats_l[idx] *= g
        floats_r[idx] *= g

    fpeak = max(
        max((abs(v) for v in floats_l), default=0.0),
        max((abs(v) for v in floats_r), default=0.0),
    )
    scale = (target_peak / fpeak) if fpeak > 1e-6 else 1.0

    lg = math.cos((pan + 1.0) * math.pi * 0.25) / math.cos(math.pi * 0.25)
    rg = math.sin((pan + 1.0) * math.pi * 0.25) / math.sin(math.pi * 0.25)

    out = array.array("h")
    for i in range(out_frames):
        lv = max(-0.98, min(0.98, floats_l[i] * scale * lg))
        rv = max(-0.98, min(0.98, floats_r[i] * scale * rg))
        out.append(int(lv * 32767.0))
        out.append(int(rv * 32767.0))
    return out


def pitch_shift_samples(samples, pitch_ratio, extra_filter=None):
    with tempfile.TemporaryDirectory(prefix="omamouse_ps_") as td:
        in_wav = os.path.join(td, "in.wav")
        write_wav(in_wav, samples)
        target_sr = int(round(SAMPLE_RATE * pitch_ratio))
        chain = "asetrate=%d,aresample=%d" % (target_sr, SAMPLE_RATE)
        if extra_filter:
            chain = chain + "," + extra_filter
        return decode_audio(in_wav, filters=chain)


def write_wav(path, samples):
    with wave.open(path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(samples.tobytes())


def extract_scroll_notches(audio_path, timestamps_ms, window_ms, target_peak, max_ms, filters="highpass=f=120"):
    full = decode_audio(audio_path, filters=filters)
    takes = []
    for t_ms in timestamps_ms:
        seg = slice_ms(full, max(0.0, t_ms - 5.0), window_ms)
        shaped = trim_and_shape(seg, target_peak, max_ms=max_ms, fade_out_ms=9.0, pan=0.0, min_ms=32.0)
        if len(shaped) > 0:
            takes.append(shaped)
    return takes


def split_scroll_directions(takes, up_peak, down_peak, max_ms=65.0):
    half = max(1, len(takes) // 2)
    up_src = takes[:half]
    down_src = takes[half:] if len(takes) > half else takes
    ups = [trim_and_shape(pitch_shift_samples(s, 1.03), up_peak, max_ms=max_ms, fade_out_ms=9.0, min_ms=32.0) for s in up_src]
    downs = [trim_and_shape(pitch_shift_samples(s, 0.96), down_peak, max_ms=max_ms, fade_out_ms=9.0, min_ms=32.0) for s in down_src]
    return ups, downs


def extract_jc_takes(wav_path, count, down_peak, up_peak, extra_filter=None):
    full = decode_audio(wav_path, filters=extra_filter)
    downs = []
    ups = []
    for idx in range(1, count + 1):
        d = trim_and_shape(slice_ms(full, idx * 1000, 190), down_peak, max_ms=130.0, fade_out_ms=6.0, pan=-0.07)
        u = trim_and_shape(slice_ms(full, idx * 1000 + 200, 360), up_peak, max_ms=110.0, fade_out_ms=6.0, pan=-0.07)
        if len(d) > 0:
            downs.append(d)
        if len(u) > 0:
            ups.append(u)
    return downs, ups


def voice_right_from_left(left_downs, left_ups, down_peak, up_peak, pitch_ratio=0.86):
    warm_eq = "equalizer=f=850:width_type=o:width=1.2:g=2.5"
    r_downs = [
        trim_and_shape(pitch_shift_samples(s, pitch_ratio, warm_eq), down_peak * 0.96, max_ms=135.0, fade_out_ms=6.0, pan=0.07)
        for s in left_downs
    ]
    r_ups = [
        trim_and_shape(pitch_shift_samples(s, pitch_ratio + 0.02, warm_eq), up_peak * 0.95, max_ms=115.0, fade_out_ms=6.0, pan=0.07)
        for s in left_ups
    ]
    return r_downs, r_ups


def save_list(pack_dir, prefix, takes):
    names = []
    for i, samples in enumerate(takes):
        fname = "%s_%d.wav" % (prefix, i + 1)
        write_wav(os.path.join(pack_dir, fname), samples)
        names.append(fname)
    return names


def write_pack(output_root, slug, name, sound_dict):
    pack_dir = os.path.join(output_root, slug)
    os.makedirs(pack_dir, exist_ok=True)
    saved = {}
    for event_name, takes in sound_dict.items():
        saved[event_name] = save_list(pack_dir, event_name, takes)
    with open(os.path.join(pack_dir, "config.json"), "w", encoding="utf-8") as fp:
        json.dump({"name": name, "sounds": saved}, fp, indent=2)
        fp.write("\n")


def build_jc_pack(output_root, slug, name, wav_path, count, scroll_pair, middle_takes, down_peak=0.78, up_peak=0.46, extra_filter=None, right_pitch=0.86):
    downs, ups = extract_jc_takes(wav_path, count, down_peak, up_peak, extra_filter=extra_filter)
    mid = max(1, len(downs) // 2)
    l_downs = downs[:mid] if len(downs) >= 4 else downs
    l_ups = ups[: max(1, len(ups) // 2)] if len(ups) >= 4 else ups
    r_src_d = downs[mid:] if len(downs) >= 4 else downs
    r_src_u = ups[max(1, len(ups) // 2) :] if len(ups) >= 4 else ups
    r_downs, r_ups = voice_right_from_left(r_src_d, r_src_u, down_peak, up_peak, pitch_ratio=right_pitch)
    side_downs = [trim_and_shape(pitch_shift_samples(s, 1.09), down_peak * 0.84, max_ms=110.0, pan=-0.10) for s in l_downs[:2]]

    write_pack(output_root, slug, name, {
        "left_down": l_downs,
        "left_up": l_ups,
        "right_down": r_downs,
        "right_up": r_ups,
        "middle_down": middle_takes,
        "side_down": side_downs,
        "scroll_up": scroll_pair[0],
        "scroll_down": scroll_pair[1],
    })


def build_thock_pack(output_root, slug, name, zip_path, scroll_pair, middle_takes):
    tmp_dir = tempfile.mkdtemp(prefix="omamouse_")
    try:
        subprocess.run(["bsdtar", "-xf", zip_path, "-C", tmp_dir], check=True)
        ld = trim_and_shape(decode_audio(os.path.join(tmp_dir, "1.wav"), "highpass=f=80"), 0.78, max_ms=130.0, pan=-0.07)
        lu = trim_and_shape(decode_audio(os.path.join(tmp_dir, "2.wav"), "highpass=f=80"), 0.46, max_ms=110.0, pan=-0.07)
        rd_raw = decode_audio(os.path.join(tmp_dir, "3.wav"), "highpass=f=80")
        ru_raw = decode_audio(os.path.join(tmp_dir, "4.wav"), "highpass=f=80")
        rd = trim_and_shape(pitch_shift_samples(rd_raw, 0.92, "equalizer=f=900:width_type=o:width=1.2:g=2.0"), 0.75, max_ms=130.0, pan=0.07)
        ru = trim_and_shape(pitch_shift_samples(ru_raw, 0.93), 0.44, max_ms=110.0, pan=0.07)
        sd = trim_and_shape(pitch_shift_samples(ld, 1.08), 0.66, max_ms=110.0, pan=-0.10)
        write_pack(output_root, slug, name, {
            "left_down": [ld],
            "left_up": [lu],
            "right_down": [rd],
            "right_up": [ru],
            "middle_down": middle_takes,
            "side_down": [sd],
            "scroll_up": scroll_pair[0],
            "scroll_down": scroll_pair[1],
        })
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def build_mx620_pack(output_root, scroll_dir, scroll_pair, middle_takes):
    full = decode_audio(os.path.join(scroll_dir, "hunter_click_1.mp3"), "highpass=f=90")
    ld = trim_and_shape(slice_ms(full, 0.0, 85.0), 0.78, max_ms=80.0, pan=-0.07)
    lu = trim_and_shape(slice_ms(full, 95.0, 110.0), 0.48, max_ms=90.0, pan=-0.07)
    r_downs, r_ups = voice_right_from_left([ld], [lu], 0.76, 0.46, pitch_ratio=0.86)
    sd = trim_and_shape(pitch_shift_samples(ld, 1.08), 0.66, max_ms=80.0, pan=-0.10)
    write_pack(output_root, "logitech-mx-620", "Logitech MX 620", {
        "left_down": [ld],
        "left_up": [lu],
        "right_down": r_downs,
        "right_up": r_ups,
        "middle_down": middle_takes,
        "side_down": [sd],
        "scroll_up": scroll_pair[0],
        "scroll_down": scroll_pair[1],
    })


def build_g305_pack(output_root, unique_dir, scroll_pair, middle_takes):
    full = decode_audio(os.path.join(unique_dir, "g305_mouse.mp3"), "highpass=f=90")
    l_downs = [
        trim_and_shape(slice_ms(full, 105.0, 90.0), 0.78, max_ms=85.0, pan=-0.07),
        trim_and_shape(slice_ms(full, 348.0, 90.0), 0.78, max_ms=85.0, pan=-0.07),
        trim_and_shape(slice_ms(full, 585.0, 90.0), 0.78, max_ms=85.0, pan=-0.07),
    ]
    l_ups = [
        trim_and_shape(slice_ms(full, 224.0, 90.0), 0.46, max_ms=80.0, pan=-0.07),
        trim_and_shape(slice_ms(full, 450.0, 90.0), 0.46, max_ms=80.0, pan=-0.07),
        trim_and_shape(slice_ms(full, 702.0, 90.0), 0.46, max_ms=80.0, pan=-0.07),
    ]
    r_downs_raw = [
        trim_and_shape(slice_ms(full, 2098.0, 90.0), 0.76, max_ms=85.0, pan=0.07),
        trim_and_shape(slice_ms(full, 2340.0, 90.0), 0.76, max_ms=85.0, pan=0.07),
    ]
    r_ups_raw = [
        trim_and_shape(slice_ms(full, 2224.0, 90.0), 0.44, max_ms=80.0, pan=0.07),
        trim_and_shape(slice_ms(full, 2454.0, 90.0), 0.44, max_ms=80.0, pan=0.07),
    ]
    r_downs = [trim_and_shape(pitch_shift_samples(s, 0.90, "equalizer=f=850:width_type=o:width=1.2:g=2.0"), 0.75, max_ms=90.0, pan=0.07) for s in r_downs_raw]
    r_ups = [trim_and_shape(pitch_shift_samples(s, 0.91), 0.44, max_ms=85.0, pan=0.07) for s in r_ups_raw]
    side_downs = [trim_and_shape(slice_ms(full, 4530.0, 90.0), 0.68, max_ms=85.0, pan=-0.10)]
    write_pack(output_root, "logitech-g305", "Logitech G305", {
        "left_down": l_downs,
        "left_up": l_ups,
        "right_down": r_downs,
        "right_up": r_ups,
        "middle_down": middle_takes,
        "side_down": side_downs,
        "scroll_up": scroll_pair[0],
        "scroll_down": scroll_pair[1],
    })


def build_classic_office_pack(output_root, unique_dir, scroll_pair, middle_takes):
    full = decode_audio(os.path.join(unique_dir, "owlstorm_mouse.mp3"), "highpass=f=100")
    l_downs = [
        trim_and_shape(slice_ms(full, 545.0, 95.0), 0.78, max_ms=85.0, pan=-0.07),
        trim_and_shape(slice_ms(full, 2484.0, 85.0), 0.78, max_ms=80.0, pan=-0.07),
        trim_and_shape(slice_ms(full, 2618.0, 85.0), 0.78, max_ms=80.0, pan=-0.07),
    ]
    l_ups = [
        trim_and_shape(slice_ms(full, 682.0, 95.0), 0.46, max_ms=85.0, pan=-0.07),
        trim_and_shape(slice_ms(full, 2580.0, 45.0), 0.46, max_ms=55.0, pan=-0.07),
        trim_and_shape(slice_ms(full, 2714.0, 95.0), 0.46, max_ms=85.0, pan=-0.07),
    ]
    r_downs, r_ups = voice_right_from_left(l_downs, l_ups, 0.76, 0.44, pitch_ratio=0.87)
    side_downs = [trim_and_shape(pitch_shift_samples(l_downs[0], 1.08), 0.66, max_ms=80.0, pan=-0.10)]
    write_pack(output_root, "classic-office", "Classic Office", {
        "left_down": l_downs,
        "left_up": l_ups,
        "right_down": r_downs,
        "right_up": r_ups,
        "middle_down": middle_takes,
        "side_down": side_downs,
        "scroll_up": scroll_pair[0],
        "scroll_down": scroll_pair[1],
    })


def build_budget_pack(output_root, scroll_dir, scroll_pair, middle_takes):
    left_full = decode_audio(os.path.join(scroll_dir, "Computer_mouse_single_click.ogg"), "highpass=f=110")
    right_full = decode_audio(os.path.join(scroll_dir, "Computer_mouse_right_click.ogg"), "highpass=f=110")
    ld = trim_and_shape(slice_ms(left_full, 290.0, 90.0), 0.76, max_ms=85.0, pan=-0.07)
    lu = trim_and_shape(slice_ms(left_full, 382.0, 100.0), 0.46, max_ms=85.0, pan=-0.07)
    rd = trim_and_shape(slice_ms(right_full, 305.0, 115.0), 0.74, max_ms=95.0, pan=0.07)
    ru = trim_and_shape(slice_ms(right_full, 425.0, 110.0), 0.44, max_ms=85.0, pan=0.07)
    sd = trim_and_shape(pitch_shift_samples(ld, 1.09), 0.64, max_ms=80.0, pan=-0.10)
    write_pack(output_root, "budget-generic", "Budget Generic", {
        "left_down": [ld],
        "left_up": [lu],
        "right_down": [rd],
        "right_up": [ru],
        "middle_down": middle_takes,
        "side_down": [sd],
        "scroll_up": scroll_pair[0],
        "scroll_down": scroll_pair[1],
    })


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sources", default=os.environ.get("OMAMOUSE_SOURCES", ""))
    args = parser.parse_args()
    if not args.sources or not os.path.isdir(args.sources):
        sys.stderr.write("Missing --sources directory (or OMAMOUSE_SOURCES env var)\n")
        sys.exit(1)
    scratch = args.sources
    jc_dir = os.path.join(scratch, "jc")
    scroll_dir = os.path.join(scratch, "scroll")
    unique_dir = os.path.join(scratch, "unique_scroll")
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    output_root = os.path.join(project_root, "soundpacks")

    if os.path.isdir(output_root):
        shutil.rmtree(output_root)
    os.makedirs(output_root, exist_ok=True)

    scroll_mx_master = split_scroll_directions(
        extract_scroll_notches(
            os.path.join(unique_dir, "mx_master_scroll.mp3"),
            [54210.0, 54368.0, 55628.0, 55912.0, 64220.0, 65392.0, 65568.0],
            window_ms=75.0, target_peak=0.44, max_ms=58.0, filters="highpass=f=130,lowpass=f=7200"
        ),
        0.44, 0.42, max_ms=58.0
    )

    scroll_mx_ergo = split_scroll_directions(
        extract_scroll_notches(
            os.path.join(unique_dir, "loottool_wheel.mp3"),
            [245.0, 1168.0, 1280.0, 1838.0],
            window_ms=85.0, target_peak=0.46, max_ms=68.0, filters="highpass=f=120,lowpass=f=6500"
        ),
        0.46, 0.44, max_ms=68.0
    )

    scroll_mx_620 = split_scroll_directions(
        extract_scroll_notches(
            os.path.join(scroll_dir, "hunter_scroll_slow.mp3"),
            [248.0, 318.0, 375.0, 435.0, 510.0, 592.0, 815.0],
            window_ms=68.0, target_peak=0.46, max_ms=56.0, filters="highpass=f=130,lowpass=f=7500"
        ),
        0.46, 0.44, max_ms=56.0
    )

    scroll_g305 = split_scroll_directions(
        extract_scroll_notches(
            os.path.join(unique_dir, "g305_mouse.mp3"),
            [8820.0, 8878.0, 12730.0, 13222.0, 13640.0, 14350.0],
            window_ms=72.0, target_peak=0.46, max_ms=58.0, filters="highpass=f=130,lowpass=f=8200"
        ),
        0.46, 0.44, max_ms=58.0
    )

    scroll_orochi = split_scroll_directions(
        extract_scroll_notches(
            os.path.join(unique_dir, "orochi_wheel.mp3"),
            [85.0, 200.0, 408.0, 1418.0, 1718.0, 2715.0, 2895.0, 3772.0],
            window_ms=68.0, target_peak=0.48, max_ms=54.0, filters="highpass=f=130,lowpass=f=9000"
        ),
        0.48, 0.46, max_ms=54.0
    )

    scroll_mamba = split_scroll_directions(
        extract_scroll_notches(
            os.path.join(unique_dir, "razer_mamba_scroll.mp3"),
            [1958.0, 3850.0, 4845.0, 5998.0, 7012.0, 8668.0],
            window_ms=80.0, target_peak=0.48, max_ms=68.0, filters="highpass=f=120,lowpass=f=8000"
        ),
        0.48, 0.46, max_ms=68.0
    )

    rival_up = extract_scroll_notches(
        os.path.join(unique_dir, "ava_scroll_up.mp3"),
        [11188.0, 14482.0, 14510.0, 32667.0],
        window_ms=65.0, target_peak=0.44, max_ms=54.0, filters="highpass=f=140,lowpass=f=8500"
    )
    rival_down = extract_scroll_notches(
        os.path.join(unique_dir, "ava_scroll_down.mp3"),
        [720.0, 3092.0, 9880.0, 15788.0],
        window_ms=65.0, target_peak=0.44, max_ms=54.0, filters="highpass=f=140,lowpass=f=8500"
    )
    scroll_rival = (rival_up, rival_down)

    scroll_asus = split_scroll_directions(
        extract_scroll_notches(
            os.path.join(scroll_dir, "blwuens_scroll.mp3"),
            [618.0, 1125.0, 1522.0, 3640.0, 4140.0, 4485.0, 5000.0, 5538.0],
            window_ms=60.0, target_peak=0.42, max_ms=48.0, filters="highpass=f=150,lowpass=f=8500"
        ),
        0.42, 0.40, max_ms=48.0
    )

    scroll_classic = split_scroll_directions(
        extract_scroll_notches(
            os.path.join(unique_dir, "owlstorm_mouse.mp3"),
            [8825.0, 8852.0, 8888.0, 8928.0, 10925.0, 10965.0],
            window_ms=58.0, target_peak=0.42, max_ms=48.0, filters="highpass=f=160,lowpass=f=8200"
        ),
        0.42, 0.40, max_ms=48.0
    )

    scroll_budget = split_scroll_directions(
        extract_scroll_notches(
            os.path.join(scroll_dir, "lartti_scroll.mp3"),
            [1355.0, 1628.0, 1682.0, 1752.0, 1785.0, 1828.0, 2085.0],
            window_ms=55.0, target_peak=0.38, max_ms=44.0, filters="highpass=f=170,lowpass=f=7500"
        ),
        0.38, 0.36, max_ms=44.0
    )

    scroll_silent = split_scroll_directions(
        extract_scroll_notches(
            os.path.join(scroll_dir, "silent_1.mp3"),
            [43968.0, 44208.0, 44675.0, 49322.0, 49882.0, 50308.0],
            window_ms=62.0, target_peak=0.26, max_ms=46.0, filters="highpass=f=160,lowpass=f=3000"
        ),
        0.26, 0.24, max_ms=46.0
    )

    m3_general = extract_scroll_notches(
        os.path.join(scroll_dir, "ava_scroll_slow.mp3"),
        [1192.0, 4963.0, 7285.0, 8520.0],
        window_ms=65.0, target_peak=0.68, max_ms=58.0, filters="highpass=f=100"
    )
    m3_rival, _ = extract_jc_takes(os.path.join(jc_dir, "rival-3-middle.wav"), 6, 0.72, 0.42)
    m3_silent = [trim_and_shape(pitch_shift_samples(s, 0.90, "lowpass=f=3200"), 0.46, max_ms=55.0) for s in m3_general[:2]]

    build_jc_pack(output_root, "logitech-mx-master-3", "Logitech MX Master 3", os.path.join(jc_dir, "mx-master-3.wav"), 4, scroll_mx_master, m3_general, right_pitch=0.86)
    build_jc_pack(output_root, "logitech-mx-ergo", "Logitech MX Ergo", os.path.join(jc_dir, "ergo-mx.wav"), 6, scroll_mx_ergo, m3_general, right_pitch=0.86)
    build_mx620_pack(output_root, scroll_dir, scroll_mx_620, m3_general)
    build_g305_pack(output_root, unique_dir, scroll_g305, m3_general)
    build_thock_pack(output_root, "razer-orochi-v2", "Razer Orochi V2", os.path.join(scratch, "orochi_v2.zip"), scroll_orochi, m3_general)
    build_jc_pack(output_root, "steelseries-rival-3", "SteelSeries Rival 3", os.path.join(jc_dir, "rival-3.wav"), 7, scroll_rival, m3_rival, right_pitch=0.87)
    build_jc_pack(output_root, "compact-microswitch", "Compact Microswitch", os.path.join(jc_dir, "sd-standard.wav"), 7, scroll_mamba, m3_general, right_pitch=0.87)
    build_jc_pack(output_root, "asus-standard", "ASUS Standard", os.path.join(jc_dir, "asus-mouse.wav"), 7, scroll_asus, m3_general, right_pitch=0.87)
    build_classic_office_pack(output_root, unique_dir, scroll_classic, m3_general)
    build_budget_pack(output_root, scroll_dir, scroll_budget, m3_general)
    build_jc_pack(output_root, "silent-mouse", "Silent Mouse", os.path.join(jc_dir, "ps5-dull.wav"), 7, scroll_silent, m3_silent, down_peak=0.52, up_peak=0.30, extra_filter="lowpass=f=3600", right_pitch=0.88)

    print("Built 11 unique real mouse soundpacks cleanly")


if __name__ == "__main__":
    main()
