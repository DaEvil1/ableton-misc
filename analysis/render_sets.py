"""Render Ableton Live sets to MP3 without opening Ableton.

For each .als under SRC (Backup folders skipped) that has arrangement content:
  * audio clips are placed at their arrangement positions (loops, warp
    markers / time-stretch, track volume + pan + mute, group tracks)
  * MIDI tracks are played through their saved Komplete Kontrol (VST3) preset
    using pedalboard. Komplete Kontrol only loads its instrument while its
    window is open, so a plugin window pops up for each MIDI track (it closes
    by itself as soon as the instrument makes sound).
  * the mix is peak-normalised to -1 dBFS and encoded to OUT/<set>.mp3 with
    ffmpeg, at the highest bitrate (max 128 kbps) that keeps it under 50 MB.

Tempo automation is followed, including the jump the Looper makes with
"Set & Follow Song Tempo". --tempo-map "beat:bpm,beat:bpm" overrides it.

MIDI tracks render in parallel, --jobs at a time (default 4): each track runs
in its own Python process with its own Komplete Kontrol, so up to that many
plugin windows are open at once. Each running track keeps a temporary stem on
disk (about 21 MB per minute of song), and each plugin instance uses its own
RAM for the instrument. --jobs 1 renders one track at a time in this process.

NOT included: Ableton's own effects/returns, Ableton-native instruments,
other automation.

Usage (run with the basic-pitch venv python):
  python -I render_sets.py SRC OUT [--only TEXT] [--no-plugins] [--force]
                                   [--max-editor-secs 120] [--jobs 4]
                                   [--tempo-map "0:181.3,609.3:130.84"]
                                   [--extra "FILE|ANCHOR|START|END[|GAIN];..."] [--no-resampling]

Utility devices on a track (and its groups) are applied: gain, balance, mute.

Resampling: an audio track whose input is "Resampling" holds a recording of
Ableton's own output. If such a track covers at least 90% of the arrangement,
its audio is used as the mixdown as it is (no instruments are rendered).
Otherwise it's left out, since adding it to the other tracks would double the
mix. --no-resampling always renders the tracks instead.

--extra loops an audio file into the mix between two arrangement beats, with
the loop's phase counted from ANCHOR. It's for putting back sound that was heard
but never recorded into the arrangement (a Looper playing on its own). FILE is
relative to the set's folder unless absolute. Use it with --only for one set.
"""
import gzip
import importlib.util
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET

import numpy as np
import soundfile as sf

HERE = os.path.dirname(os.path.abspath(__file__))
# Loaded by path, not with a plain import: the parallel workers run this file
# with python -I, which leaves the script's own folder off sys.path.
_spec = importlib.util.spec_from_file_location('als_midi_export', os.path.join(HERE, 'als_midi_export.py'))
amx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(amx)

SR = 44100
KK_PATH = r'C:\Program Files\Common Files\VST3\Komplete Kontrol.vst3'
MAX_MB = 50
BITRATES = [128, 112, 96, 80, 64, 48, 32]
TAIL_SEC = 4.0
CHUNK_SEC = 30.0
LIMIT_ABOVE_P99_DB = 9.0  # peaks more than this above the song's loud parts are limited, not normalised to
JA = '.ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+'

LOG = None
TMAP_OVERRIDE = None  # from --tempo-map
TMAP = None  # [(start_beat, bpm), ...] used by b2s
_TM_B, _TM_S = [], []


def set_tmap(tmap):
    """tmap: [(start_beat, bpm), ...]. Precomputes segment start times."""
    global TMAP, _TM_B, _TM_S
    # stable sort by beat; where several points share a beat (a tempo jump),
    # the last one in the given order wins
    last = {}
    for b, bpm in sorted(tmap, key=lambda p: p[0]):
        last[round(b, 6)] = (b, bpm)
    TMAP = list(last.values())
    _TM_B = [b for b, _ in TMAP]
    _TM_S = [0.0]
    for i in range(1, len(TMAP)):
        b0, bpm = TMAP[i - 1]
        _TM_S.append(_TM_S[-1] + (TMAP[i][0] - b0) * 60.0 / bpm)


def b2s(beat, spb=None):
    """Arrangement beat -> seconds, following the tempo map."""
    if not TMAP:
        return beat * spb
    import bisect
    i = max(0, bisect.bisect_right(_TM_B, beat) - 1)
    return _TM_S[i] + (beat - TMAP[i][0]) * 60.0 / TMAP[i][1]


_LOG_LOCK = threading.Lock()


def log(msg):
    line = f'[{time.strftime("%H:%M:%S")}] {msg}'
    with _LOG_LOCK:
        print(line, flush=True)
        if LOG:
            LOG.write(line + '\n')
            LOG.flush()


def setup_tempo(ls):
    """Load the set's tempo map (or the --tempo-map override). Returns (bpm, tempos)."""
    tm_events, bpm, _ = amx.tempo_map(ls)
    if TMAP_OVERRIDE:
        set_tmap(TMAP_OVERRIDE)
        return bpm, TMAP_OVERRIDE
    tempos = [(e[0] / amx.PPQ, 60_000_000 / int.from_bytes(e[2][3:6], 'big'))
              for e in tm_events if e[2][:2] == bytes([0xFF, 0x51])]
    set_tmap(tempos)
    return bpm, tempos


def find_ffmpeg():
    p = shutil.which('ffmpeg')
    if p:
        return p
    base = os.path.expandvars(r'%LOCALAPPDATA%\Microsoft\WinGet\Packages')
    for root, _, files in os.walk(base):
        if 'ffmpeg.exe' in files:
            return os.path.join(root, 'ffmpeg.exe')
    sys.exit('ffmpeg not found')


V = amx.val


# ------------------------------------------------------------------ mixer
def mixer_of(tr):
    return tr.find('DeviceChain/Mixer')


EXTRAS = []  # from --extra: [(file, anchor_beat, start_beat, end_beat, gain)]


def parse_extras(text):
    """'FILE|ANCHOR|START|END[|GAIN]' items separated by ';' (beats are arrangement beats)."""
    out = []
    for item in text.split(';'):
        if not item.strip():
            continue
        parts = item.split('|')
        f, anchor, start, end = parts[0], float(parts[1]), float(parts[2]), float(parts[3])
        out.append((f, anchor, start, end, float(parts[4]) if len(parts) > 4 else 1.0))
    return out


def add_extra(mix, spec, set_dir):
    """Loop an audio file (as-is, no warping) into the mix between two arrangement beats.

    The loop's phase is counted from the anchor beat, so several segments with
    the same anchor stay in step. Used to put back audio that was heard live but
    never recorded into the arrangement, such as a Looper playing on its own.
    """
    f, anchor, start, end, g = spec
    path = f if os.path.isabs(f) else os.path.join(set_dir, f)
    src, sr = sf.read(path, dtype='float32', always_2d=True)
    if src.shape[1] == 1:
        src = np.repeat(src, 2, axis=1)
    src = src[:, :2]
    if sr != SR:
        idx = np.linspace(0, len(src) - 1, int(len(src) * SR / sr))
        src = np.stack([np.interp(idx, np.arange(len(src)), src[:, ch]) for ch in (0, 1)], 1).astype(np.float32)
    a0 = int(round(b2s(anchor) * SR))
    i0 = max(0, int(round(b2s(start) * SR)))
    i1 = min(len(mix), int(round(b2s(end) * SR)))
    step = int(CHUNK_SEC * SR)
    for k in range(i0, i1, step):
        n = min(step, i1 - k)
        idx = (np.arange(k, k + n) - a0) % len(src)
        seg = src[idx] * g
        if k == i0:
            seg = fade(seg.copy())
        mix[k:k + n] += seg
    log(f'    + reconstruction: {os.path.basename(path)} from {b2s(start) / 60:.2f} to {b2s(end) / 60:.2f} min')


def utility_gain(t):
    """Combined linear gain, balance and mute of the enabled Utility devices on a track.

    Only the track's own device chain is read (not devices nested in racks).
    Utility's Gain is stored as a linear factor; width/channel mode are ignored.
    """
    gain, balance, muted = 1.0, 0.0, False
    devs = t.find('DeviceChain/DeviceChain/Devices')
    for d in (devs.findall('StereoGain') if devs is not None else []):
        if not V(d, 'On/Manual', True, bool):
            continue
        gain *= V(d, 'Gain/Manual', 1.0)
        balance += V(d, 'Balance/Manual', 0.0)
        if V(d, 'Mute/Manual', False, bool):
            muted = True
    return gain, balance, muted


def track_gain_pan(tr, groups):
    """Linear gain, pan (-1..1) and muted flag, including Utility devices and parent group tracks."""
    gain, muted = 1.0, False
    pan = 0.0
    t = tr
    first = True
    while t is not None:
        mx = mixer_of(t)
        if mx is not None:
            gain *= V(mx, 'Volume/Manual', 1.0)
            if V(mx, 'Speaker/Manual', True, bool) is False:
                muted = True
            if first:
                pan = V(mx, 'Pan/Manual', 0.0)
        ug, ub, um = utility_gain(t)
        gain *= ug
        muted = muted or um
        if first:
            pan = max(-1.0, min(1.0, pan + ub))
        first = False
        gid = V(t, 'TrackGroupId', -1, int)
        t = groups.get(str(gid)) if gid != -1 else None
    return gain, pan, muted


def pan_gains(pan):
    return min(1.0, 1.0 - pan), min(1.0, 1.0 + pan)


# ------------------------------------------------------------------ clip timing
def clip_segments(clip, length):
    """(content_from, content_to, out_offset_from_clip_start) in clip units."""
    ls_ = V(clip, 'Loop/LoopStart', 0.0)
    le = V(clip, 'Loop/LoopEnd', 0.0)
    loop_on = V(clip, 'Loop/LoopOn', False, bool)
    start = ls_ + V(clip, 'Loop/StartRelative', 0.0)
    segs = []
    if loop_on and le > ls_:
        pos, c = 0.0, start
        while pos < length - 1e-9 and len(segs) < 100000:
            take = min((le - c) if c < le else (length - pos), length - pos)
            if take <= 1e-9:
                c = ls_
                continue
            segs.append((c, c + take, pos))
            pos += take
            c = ls_
    else:
        segs.append((start, start + length, 0.0))
    return segs


def warp_fn(clip):
    wm = sorted((float(w.get('BeatTime')), float(w.get('SecTime')))
                for w in clip.iterfind('WarpMarkers/WarpMarker'))
    if len(wm) < 2:
        b0, s0 = wm[0] if wm else (0.0, 0.0)
        return lambda b: s0 + (b - b0) * 0.5  # fallback 120 bpm
    bt = np.array([w[0] for w in wm])
    st = np.array([w[1] for w in wm])

    def f(b):
        if b <= bt[0]:
            i = 0
        elif b >= bt[-1]:
            i = len(bt) - 2
        else:
            i = int(np.searchsorted(bt, b) - 1)
        return st[i] + (b - bt[i]) * (st[i + 1] - st[i]) / (bt[i + 1] - bt[i])
    return f


def fade(seg, n=int(0.003 * SR)):
    n = min(n, len(seg) // 2)
    if n > 0:
        r = np.linspace(0, 1, n, dtype=np.float32)[:, None]
        seg[:n] *= r
        seg[-n:] *= r[::-1]
    return seg


def add_audio_track(mix, tr, set_dir, spb, gl, gr, warnings):
    arr = tr.find('DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events')
    n = 0
    stretched = 0
    from pedalboard import time_stretch
    for clip in (arr.findall('AudioClip') if arr is not None else []):
        if V(clip, 'Disabled', False, bool):
            continue
        fr = clip.find('SampleRef/FileRef')
        rel, ab = V(fr, 'RelativePath', '', str), V(fr, 'Path', '', str)
        path = os.path.join(set_dir, rel) if rel and os.path.exists(os.path.join(set_dir, rel)) else ab
        if not path or not os.path.exists(path):
            warnings.append(f'missing audio file {rel or ab}')
            continue
        info = sf.info(path)
        gain = V(clip, 'SampleVolume', 1.0)
        if V(clip, 'PitchCoarse', 0.0) or V(clip, 'PitchFine', 0.0):
            warnings.append(f'clip pitch shift ignored: {os.path.basename(path)}')
        pos = V(clip, 'CurrentStart', 0.0)
        length = V(clip, 'CurrentEnd', 0.0) - pos
        warped = V(clip, 'IsWarped', True, bool)
        if warped:
            w = warp_fn(clip)
            segs = clip_segments(clip, length)
        else:
            w = lambda s: s  # noqa: E731
            segs = clip_segments(clip, length * spb)
        for c0, c1, off in segs:
            if warped:
                out0 = b2s(pos + off, spb)
                out_len = b2s(pos + off + (c1 - c0), spb) - out0
                s0, s1 = w(c0), w(c1)
            else:
                out0 = b2s(pos, spb) + off
                out_len = c1 - c0
                s0, s1 = c0, c1
            i0 = int(round(out0 * SR))
            n_out = int(round(out_len * SR))
            a, b = int(round(s0 * info.samplerate)), int(round(s1 * info.samplerate))
            a_c, b_c = max(0, a), min(info.frames, b)
            if n_out <= 0 or b_c <= a_c:
                continue
            src, _ = sf.read(path, start=a_c, stop=b_c, dtype='float32', always_2d=True)
            if src.shape[1] == 1:
                src = np.repeat(src, 2, axis=1)
            src = src[:, :2]
            if a < 0:
                src = np.vstack([np.zeros((-a, 2), np.float32), src])
            ratio = (b - a) / info.samplerate / out_len
            if info.samplerate != SR or abs(ratio - 1) > 0.002:
                src = time_stretch(src.T.copy(), info.samplerate, stretch_factor=ratio).T
                if info.samplerate != SR:
                    idx = np.linspace(0, len(src) - 1, int(len(src) * SR / info.samplerate))
                    src = np.stack([np.interp(idx, np.arange(len(src)), src[:, ch]) for ch in (0, 1)], 1)
                stretched += 1
            seg = np.zeros((n_out, 2), np.float32)
            m = min(n_out, len(src))
            seg[:m] = src[:m]
            seg = fade(seg)
            seg[:, 0] *= gl * gain
            seg[:, 1] *= gr * gain
            end = min(i0 + n_out, len(mix))
            if end > i0 >= 0:
                mix[i0:end] += seg[:end - i0]
        n += 1
    return n, stretched


# ------------------------------------------------------------------ MIDI / plugin
def juce_b64(data):
    bits = np.unpackbits(np.frombuffer(data, np.uint8), bitorder='little')
    bits = np.concatenate([bits, np.zeros((-len(bits)) % 6, np.uint8)]).reshape(-1, 6)
    idx = bits @ np.array([1, 2, 4, 8, 16, 32])
    return f'{len(data)}.' + ''.join(JA[i] for i in idx)


def kk_state_blob(dev):
    hexs = lambda e: re.sub(r'\s+', '', e.text or '') if e is not None else ''  # noqa: E731
    proc = bytes.fromhex(hexs(dev.find('.//ProcessorState')))
    ctrl_hex = hexs(dev.find('.//ControllerState'))
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<VST3PluginState><IComponent>'
           + juce_b64(proc) + '</IComponent>')
    if ctrl_hex:
        xml += '<IEditController>' + juce_b64(bytes.fromhex(ctrl_hex)) + '</IEditController>'
    xml += '</VST3PluginState>'
    data = xml.encode() + b'\x00'
    # JUCE copyXmlToBinary: magic 'VC2!' + little-endian length + UTF-8 XML + NUL
    return (0x21324356).to_bytes(4, 'little') + len(data).to_bytes(4, 'little') + data


def midi_track_messages(tr, spb):
    """All arrangement MIDI as [(bytes, seconds)], plus pitches used."""
    cmap = amx.controller_map(tr)
    arr = tr.find('DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events')
    events = []
    end_beats = 0.0
    for clip in (arr.findall('MidiClip') if arr is not None else []):
        if V(clip, 'Disabled', False, bool):
            continue
        notes, ctrls, length = amx.render_clip(clip, cmap, arrangement=True)
        pos = V(clip, 'CurrentStart', float(clip.get('Time')))
        events += amx.midi_events(notes, ctrls, pos)
        end_beats = max(end_beats, pos + length)
    events.sort(key=lambda e: (e[0], e[1]))
    msgs = [(ev, b2s(tick / amx.PPQ, spb)) for tick, _, ev in events]
    pitches = [ev[1] for ev, _ in msgs if ev[0] & 0xF0 == 0x90]
    return msgs, pitches, end_beats


class KK:
    def __init__(self):
        self.plug = None

    def load(self):
        from pedalboard import load_plugin
        t = time.time()
        self.plug = load_plugin(KK_PATH)
        log(f'    Komplete Kontrol loaded ({time.time() - t:.0f}s)')

    def probe(self, pitches):
        ev = []
        for k in pitches:
            ev += [(bytes([0x90, k, 100]), 0.02), (bytes([0x80, k, 64]), 0.6)]
        a = self.plug(ev, duration=1.0, sample_rate=SR, num_channels=2, buffer_size=512, reset=False)
        return float(np.sqrt((a ** 2).mean()))

    def silence(self, secs=3.0):
        off = [(bytes([0xB0 | ch, 123, 0]), 0.0) for ch in range(16)]
        self.plug(off, duration=secs, sample_rate=SR, num_channels=2, buffer_size=512, reset=False)

    def prepare(self, dev, pitches, max_editor):
        if self.plug is None:
            self.load()
        t = time.time()
        self.plug.raw_state = kk_state_blob(dev)
        log(f'    preset applied ({time.time() - t:.0f}s); opening plugin window to load instrument...')
        probe_keys = sorted(set(pitches), key=pitches.count, reverse=True)[:4] or [60]
        waited = 0
        while waited < max_editor:
            step = 10 if waited else 15
            close = threading.Event()
            threading.Timer(step, close.set).start()
            self.plug.show_editor(close)
            waited += step
            if self.probe(probe_keys) > 1e-5:
                self.silence()
                log(f'    instrument ready after {waited}s')
                return True
        self.silence()
        return False


def render_start(msgs):
    """First sample worth rendering: 1 s before the track's first MIDI event."""
    return max(0, int((msgs[0][1] - 1.0) * SR)) if msgs else 0


def render_midi_track(dest, offset, total, kk, tr, dev, spb, gl, gr, max_editor, warnings, name):
    """Render one MIDI track through Komplete Kontrol and add it into dest.

    dest holds song samples [offset, total); the track is rendered from 1 s
    before its first event to the end of the song.
    """
    msgs, pitches, _ = midi_track_messages(tr, spb)
    if not msgs:
        return False, 0.0
    ok = kk.prepare(dev, pitches, max_editor)
    if not ok:
        log('    no sound yet; retrying with a freshly loaded Komplete Kontrol')
        kk.plug = None
        ok = kk.prepare(dev, pitches, max_editor)
    if not ok:
        warnings.append(f'{name}: instrument made no sound in the probe after {max_editor}s; rendered anyway')
    i, chunk = max(offset, render_start(msgs)), int(CHUNK_SEC * SR)
    mi = 0
    peak = 0.0
    t = time.time()
    while i < total:
        n = min(chunk, total - i)
        t0, t1 = i / SR, (i + n) / SR
        part = []
        while mi < len(msgs) and msgs[mi][1] < t1:
            part.append((msgs[mi][0], max(0.0, msgs[mi][1] - t0)))
            mi += 1
        a = kk.plug(part, duration=n / SR, sample_rate=SR, num_channels=2, buffer_size=512,
                    reset=False).T
        a = a[:n]
        peak = max(peak, float(np.abs(a).max()) if len(a) else 0.0)
        j = i - offset
        dest[j:j + len(a), 0] += a[:, 0] * gl
        dest[j:j + len(a), 1] += a[:, 1] * gr
        i += n
    kk.silence()
    log(f'    rendered {total / SR / 60:.1f} min in {time.time() - t:.0f}s (peak {peak:.2f})')
    if peak < 1e-4:
        warnings.append(f'{name}: rendered silent')
    return True, peak


def find_kk_device(tr):
    """(device, problem) for a MIDI track: the first enabled Komplete Kontrol plugin."""
    dev = next((d for d in tr.iter('PluginDevice') if V(d, 'On/Manual', True, bool)), None)
    if dev is None:
        return None, 'no VST instrument'
    pname = V(dev.find('PluginDesc')[0], 'Name', '', str)
    if pname != 'Komplete Kontrol':
        return None, f'plugin {pname} not supported'
    return dev, None


# ------------------------------------------------------------------ parallel workers
def worker_main(als, track_index, stem_path, max_editor):
    """Child process: render one MIDI track to a float32 stereo stem file.

    Prints log lines, then one 'RESULT {json}' line for the parent.
    """
    import json
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    ls = ET.fromstring(gzip.open(als).read()).find('LiveSet')
    bpm, _ = setup_tempo(ls)
    spb = 60.0 / bpm
    total = int((b2s(set_length_beats(ls), spb) + TAIL_SEC) * SR)
    tr = list(ls.find('Tracks'))[track_index]
    name = amx.track_name(tr)
    dev, problem = find_kk_device(tr)
    res = dict(ok=False, offset=0, peak=0.0, warnings=[])
    if dev is not None:
        msgs, _, _ = midi_track_messages(tr, spb)
        offset = render_start(msgs)
        res['offset'] = offset
        stem = np.memmap(stem_path, dtype=np.float32, mode='w+', shape=(max(1, total - offset), 2))
        try:
            ok, peak = render_midi_track(stem, offset, total, KK(), tr, dev, spb, 1.0, 1.0,
                                         max_editor, res['warnings'], name)
            res.update(ok=ok, peak=peak)
        except Exception as e:
            res['warnings'].append(f'{name}: plugin render failed: {e}')
        stem.flush()
        del stem
    else:
        res['warnings'].append(f'{name}: {problem}')
    print('RESULT ' + json.dumps(res), flush=True)


def run_parallel(als, tasks, n_par, max_editor, mix, tmpdir, warnings):
    """Render MIDI tasks [(track_index, name, gl, gr)], n_par at a time, and add them into mix.

    Returns {track_index: ok}.
    """
    import json
    pending = list(tasks)
    running = {}
    results = {}
    total = len(mix)

    def reader(proc, name, box):
        for raw in proc.stdout:
            line = raw.decode('utf-8', 'replace').rstrip()
            if line.startswith('RESULT '):
                box['res'] = json.loads(line[7:])
            elif 'kontakt.app]' in line or 'cannot resolve resource' in line:
                continue  # Kontakt's own console chatter (e.g. VirtualUnlock warnings on exit)
            elif line:
                log(f'    [{name}] {line.split("] ", 1)[-1].strip()}')

    def start(task):
        idx, name, gl, gr = task
        stem = os.path.join(tmpdir, f'stem_{idx}.f32')
        cmd = [sys.executable, '-I', os.path.abspath(__file__), '--worker', als, str(idx), stem, str(max_editor)]
        if TMAP_OVERRIDE:
            cmd += ['--tempo-map', ','.join(f'{b}:{t}' for b, t in TMAP_OVERRIDE)]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        box = {}
        th = threading.Thread(target=reader, args=(proc, name, box), daemon=True)
        th.start()
        running[idx] = (proc, th, box, task, stem)
        log(f'    + {name}: MIDI via Komplete Kontrol (started, {len(running)} running)')

    while pending or running:
        while pending and len(running) < n_par:
            start(pending.pop(0))
        time.sleep(0.5)
        for idx in [i for i, r in running.items() if r[0].poll() is not None]:
            proc, th, box, (_, name, gl, gr), stem = running.pop(idx)
            th.join(5)
            res = box.get('res')
            if not res:
                warnings.append(f'{name}: render process ended without a result (exit {proc.returncode})')
                results[idx] = False
                continue
            warnings.extend(res['warnings'])
            results[idx] = res['ok']
            if res['ok'] and os.path.exists(stem):
                off = res['offset']
                s = np.memmap(stem, dtype=np.float32, mode='r', shape=(max(1, total - off), 2))
                step = int(CHUNK_SEC * SR)
                for k in range(0, len(s), step):
                    a = np.asarray(s[k:k + step])
                    mix[off + k:off + k + len(a), 0] += a[:, 0] * gl
                    mix[off + k:off + k + len(a), 1] += a[:, 1] * gr
                del s
            try:
                os.remove(stem)
            except OSError:
                pass
    return results


# ------------------------------------------------------------------ set
def set_length_beats(ls):
    end = 0.0
    for tr in ls.find('Tracks'):
        for path in ('DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events',
                     'DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events'):
            arr = tr.find(path)
            if arr is None:
                continue
            for c in arr:
                if c.tag in ('AudioClip', 'MidiClip') and not V(c, 'Disabled', False, bool):
                    end = max(end, V(c, 'CurrentEnd', 0.0))
    return end


RESAMPLE_MIN_COVER = 0.9


def is_resampling(tr):
    """An audio track recording Ableton's main output (input set to Resampling)."""
    if tr.tag != 'AudioTrack':
        return False
    tg = tr.find('DeviceChain/AudioInputRouting/Target')
    return tg is not None and tg.get('Value') == 'AudioIn/Main'


def clip_cover_beats(tr):
    """Beats of the arrangement covered by a track's enabled audio clips (overlaps counted once)."""
    arr = tr.find('DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events')
    spans = sorted((V(c, 'CurrentStart', 0.0), V(c, 'CurrentEnd', 0.0))
                   for c in (arr.findall('AudioClip') if arr is not None else [])
                   if not V(c, 'Disabled', False, bool))
    total, end = 0.0, -1e18
    for a, b in spans:
        if b > end:
            total += b - max(a, end)
            end = b
    return total


def render_set(als, out_mp3, ffmpeg, kk, use_plugins, max_editor, n_jobs=4, use_resampling=True):
    set_dir = os.path.dirname(als)
    ls = ET.fromstring(gzip.open(als).read()).find('LiveSet')
    bpm, tempos = setup_tempo(ls)
    if not TMAP_OVERRIDE and len({round(t, 3) for _, t in tempos}) > 1:
        log(f'    tempo automation followed: {len(tempos)} tempo points, '
            f'{min(t for _, t in tempos):.2f}-{max(t for _, t in tempos):.2f} bpm')
    spb = 60.0 / bpm
    beats = set_length_beats(ls)
    if beats <= 0:
        return None
    dur = b2s(beats, spb) + TAIL_SEC
    log(f'  {os.path.basename(als)}: {dur / 60:.1f} min, {bpm:.2f} bpm')
    tracks = list(ls.find('Tracks'))
    groups = {t.get('Id'): t for t in tracks if t.tag == 'GroupTrack'}
    main_gain = V(mixer_of(ls.find('MainTrack')), 'Volume/Manual', 1.0)

    tmpdir = tempfile.mkdtemp(prefix='alsrender_')
    mix_path = os.path.join(tmpdir, 'mix.f32')
    mix = np.memmap(mix_path, dtype=np.float32, mode='w+', shape=(int(dur * SR), 2))
    warnings, included, skipped = [], [], []
    midi_tasks = []  # (track_index, name, gl, gr, tr, dev)
    resampled = sorted(((clip_cover_beats(t), t) for t in tracks if is_resampling(t)),
                       key=lambda x: -x[0])
    resampled = [(c, t) for c, t in resampled if c > 0]
    use_res = use_resampling and resampled and resampled[0][0] >= RESAMPLE_MIN_COVER * beats
    try:
        if use_res:
            cover, tr = resampled[0]
            name = amx.track_name(tr)
            log(f'    using the Resampling track "{name}" as the mixdown '
                f'({cover / beats:.0%} of the arrangement); no instruments rendered')
            # It recorded Ableton's output, so the track's own fader, pan and
            # Utility (which only affect its playback) are not applied.
            n, st = add_audio_track(mix, tr, set_dir, spb, 1.0, 1.0, warnings)
            included.append(f'{name} (Resampling recording of the mix, {n} clips)')
            for c, t in resampled[1:]:
                skipped.append(f'{amx.track_name(t)} (another Resampling track)')
        elif resampled and not use_resampling:
            log(f'    Resampling track "{amx.track_name(resampled[0][1])}" ignored (--no-resampling); '
                f'rendering the tracks instead')
        elif resampled:
            log(f'    Resampling track "{amx.track_name(resampled[0][1])}" covers only '
                f'{resampled[0][0] / beats:.0%} of the arrangement; rendering the tracks instead')
        for idx, tr in enumerate(tracks if not use_res else []):
            if tr.tag not in ('AudioTrack', 'MidiTrack'):
                continue
            name = amx.track_name(tr)
            if is_resampling(tr):
                skipped.append(f'{name} (Resampling input: a recording of the mix, would double it)')
                continue
            gain, pan, muted = track_gain_pan(tr, groups)
            if muted:
                skipped.append(f'{name} (muted)')
                continue
            pl, pr = pan_gains(pan)
            gl, gr = gain * pl * main_gain, gain * pr * main_gain
            ug = utility_gain(tr)[0]
            if abs(ug - 1.0) > 1e-3 and ug > 0:
                log(f'    {name}: Utility gain {20 * math.log10(ug):+.1f} dB')
            if tr.tag == 'AudioTrack':
                n, st = add_audio_track(mix, tr, set_dir, spb, gl, gr, warnings)
                if n:
                    included.append(f'{name} (audio, {n} clips' + (f', {st} stretched' if st else '') + ')')
                    log(f'    + {name}: {n} audio clips')
                continue
            arr = tr.find('DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events')
            if arr is None or not arr.findall('MidiClip'):
                continue
            dev, problem = find_kk_device(tr)
            if dev is None:
                skipped.append(f'{name} ({problem})')
                continue
            if not use_plugins:
                skipped.append(f'{name} (MIDI, plugins disabled)')
                continue
            if not midi_track_messages(tr, spb)[0]:
                skipped.append(f'{name} (arrangement clips contain no notes)')
                continue
            midi_tasks.append((idx, name, gl, gr, tr, dev))

        if midi_tasks and n_jobs > 1:
            t = time.time()
            log(f'    rendering {len(midi_tasks)} MIDI tracks, {n_jobs} at a time')
            res = run_parallel(als, [m[:4] for m in midi_tasks], n_jobs, max_editor, mix, tmpdir, warnings)
            for idx, name, *_ in midi_tasks:
                if res.get(idx):
                    included.append(f'{name} (MIDI via Komplete Kontrol)')
            log(f'    MIDI tracks done in {time.time() - t:.0f}s')
        else:
            for idx, name, gl, gr, tr, dev in midi_tasks:
                log(f'    + {name}: MIDI via Komplete Kontrol')
                try:
                    ok, _ = render_midi_track(mix, 0, len(mix), kk, tr, dev, spb, gl, gr,
                                              max_editor, warnings, name)
                    if ok:
                        included.append(f'{name} (MIDI via Komplete Kontrol)')
                except Exception as e:
                    warnings.append(f'{name}: plugin render failed: {e}')
                    kk.plug = None  # force a fresh plugin next time

        for spec in EXTRAS:
            add_extra(mix, spec, set_dir)
            included.append(f'reconstruction: {os.path.basename(spec[0])} looped from beat {spec[2]:g} '
                            f'to {spec[3]:g} (phase from beat {spec[1]:g})')

        # pass 1: peak of every 50 ms window
        step = int(CHUNK_SEC * SR)
        W = SR // 20
        wpk = []
        for i in range(0, len(mix), step):
            a = np.abs(np.asarray(mix[i:i + step])).max(axis=1)
            n = -(-len(a) // W)
            a = np.pad(a, (0, n * W - len(a)))
            wpk.append(a.reshape(n, W).max(axis=1))
        wpk = np.concatenate(wpk) if wpk else np.zeros(1)
        peak = float(wpk.max())
        ceiling = 10 ** (-1 / 20)
        # A few moments far above the rest of the song (a bump on a boosted mic)
        # would otherwise set the level of the whole mix. Ableton would clip them;
        # here they are limited instead, and the rest is normalised.
        ref = peak
        sounding = wpk[wpk > peak * 1e-3]
        if len(sounding):
            ref = min(peak, float(np.percentile(sounding, 99)) * 10 ** (LIMIT_ABOVE_P99_DB / 20))
        scale = ceiling / ref if ref > 0 else 1.0
        wgain = None
        if ref < peak:
            g = np.minimum(1.0, ceiling / np.maximum(wpk * scale, 1e-12))
            g = np.minimum(g, np.minimum(np.r_[g[1:], 1.0], np.r_[1.0, g[:-1]]))  # look ahead/behind one window
            wgain = (np.arange(len(g)) * W + W / 2, g)
            limited = float(np.mean(g < 1.0)) * len(g) * 0.05
            log(f'    limited {20 * math.log10(peak / ref):.1f} dB of peaks over {limited:.1f} s '
                f'instead of turning the whole mix down')
        # bitrate under MAX_MB
        limit_k = MAX_MB * 8e6 * 0.97 / dur / 1000
        kbps = next((b for b in BITRATES if b <= limit_k), BITRATES[-1])
        tmp_mp3 = out_mp3 + '.part.mp3'
        p = subprocess.Popen([ffmpeg, '-hide_banner', '-loglevel', 'error', '-y',
                              '-f', 'f32le', '-ar', str(SR), '-ac', '2', '-i', 'pipe:0',
                              '-b:a', f'{kbps}k', tmp_mp3], stdin=subprocess.PIPE)
        for i in range(0, len(mix), step):
            chunk = np.asarray(mix[i:i + step]) * scale
            if wgain is not None:
                chunk *= np.interp(np.arange(i, i + len(chunk)), *wgain)[:, None]
                np.clip(chunk, -ceiling, ceiling, out=chunk)
            p.stdin.write(chunk.astype('<f4').tobytes())
        p.stdin.close()
        if p.wait() != 0:
            raise RuntimeError('ffmpeg failed')
        os.replace(tmp_mp3, out_mp3)
        size = os.path.getsize(out_mp3) / 1e6
        log(f'  -> {os.path.basename(out_mp3)}  {size:.1f} MB @ {kbps} kbps '
            f'(normalised {20 * math.log10(scale):+.1f} dB)')
        return dict(included=included, skipped=skipped, warnings=warnings, kbps=kbps, mb=size,
                    minutes=dur / 60)
    finally:
        del mix
        shutil.rmtree(tmpdir, ignore_errors=True)


def main():
    global LOG, TMAP_OVERRIDE
    if len(sys.argv) > 1 and sys.argv[1] == '--worker':
        # child process: --worker ALS TRACK_INDEX STEM_PATH MAX_EDITOR [--tempo-map ...]
        als, idx, stem, max_editor = sys.argv[2:6]
        if '--tempo-map' in sys.argv:
            spec = sys.argv[sys.argv.index('--tempo-map') + 1]
            TMAP_OVERRIDE = [(float(a), float(b)) for a, b in (x.split(':') for x in spec.split(','))]
        worker_main(als, int(idx), stem, int(max_editor))
        return
    args, flags = [], {}
    it = iter(sys.argv[1:])
    for a in it:
        if a in ('--only', '--max-editor-secs', '--tempo-map', '--jobs', '--extra'):
            flags[a] = next(it)
        elif a.startswith('--'):
            flags[a] = True
        else:
            args.append(a)
    if len(args) != 2:
        print(__doc__)
        sys.exit(1)
    src, out = map(os.path.abspath, args)
    os.makedirs(out, exist_ok=True)
    LOG = open(os.path.join(out, 'render_log.txt'), 'a', encoding='utf-8')
    use_plugins = '--no-plugins' not in flags
    max_editor = int(flags.get('--max-editor-secs', 120))
    n_jobs = max(1, int(flags.get('--jobs', 4)))
    if '--extra' in flags:
        EXTRAS.extend(parse_extras(flags['--extra']))
    if '--tempo-map' in flags:
        TMAP_OVERRIDE = sorted((float(a), float(b)) for a, b in
                               (x.split(':') for x in flags['--tempo-map'].split(',')))
        log(f'tempo map override: {TMAP_OVERRIDE}')
    ffmpeg = find_ffmpeg()
    kk = KK()

    sets = []
    for dirpath, dirnames, filenames in os.walk(src):
        ap = os.path.abspath(dirpath)
        if ap.startswith(out) or os.path.basename(ap).lower() in ('midi export', 'audio transcriptions'):
            dirnames[:] = []
            continue
        dirnames[:] = sorted(d for d in dirnames if d.lower() != 'backup')
        sets += [os.path.join(dirpath, f) for f in sorted(filenames) if f.lower().endswith('.als')]
    if '--only' in flags:
        sets = [s for s in sets if flags['--only'].lower() in s.lower()]

    log(f'=== render run: {len(sets)} sets, plugins {"on" if use_plugins else "off"} ===')
    for als in sets:
        name = os.path.splitext(os.path.basename(als))[0]
        out_mp3 = os.path.join(out, amx.safe(name) + ('' if use_plugins else ' (audio only)') + '.mp3')
        if os.path.exists(out_mp3) and '--force' not in flags:
            log(f'  {name}: already rendered, skipping')
            continue
        try:
            res = render_set(als, out_mp3, ffmpeg, kk, use_plugins, max_editor, n_jobs,
                             use_resampling='--no-resampling' not in flags)
        except Exception as e:
            log(f'  !! {name}: {e}')
            continue
        if res is None:
            log(f'  {name}: no arrangement content, skipped')
            continue
        for k in ('included', 'skipped', 'warnings'):
            for x in res[k]:
                log(f"     {dict(included='included', skipped='skipped', warnings='WARNING')[k]}: {x}")
    log('=== done ===')


if __name__ == '__main__':
    main()
