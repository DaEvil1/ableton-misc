"""Extract MIDI from Ableton Live sets (.als) into standard MIDI files.

For every .als found (recursively) under SRC it writes, into OUT/<set name>/:
  <set>.mid             arrangement: one MIDI track per Live MIDI track, clips
                        placed at their arrangement positions, tempo map +
                        time signature, MIDI CC / pitch bend / aftertouch from
                        clip envelopes.
  <set> - takes.mid     every take lane (alternate recording takes), one MIDI
                        track per lane, at arrangement positions.
  session clips/*.mid   each session-view clip slot as its own file.
and a summary.csv for the whole export.

Usage: python -I als_midi_export.py SRC OUT [--include-backups]
No third-party packages needed.
"""
import csv
import gzip
import math
import os
import re
import struct
import sys
import xml.etree.ElementTree as ET

PPQ = 960


# ---------------------------------------------------------------- MIDI writer
def vlq(n):
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    return bytes(reversed(out))


def build_track(name, events):
    """events: list of (tick, prio, bytes). prio orders events at equal ticks."""
    data = bytearray()
    if name:
        nb = name.encode('utf-8')
        data += b'\x00\xff\x03' + vlq(len(nb)) + nb
    last = 0
    for tick, _, ev in sorted(events, key=lambda e: (e[0], e[1])):
        tick = max(0, int(tick))
        data += vlq(tick - last) + ev
        last = tick
    data += b'\x00\xff\x2f\x00'
    return b'MTrk' + struct.pack('>I', len(data)) + bytes(data)


def write_smf(path, tracks):
    with open(path, 'wb') as f:
        f.write(b'MThd' + struct.pack('>IHHH', 6, 1, len(tracks), PPQ))
        for t in tracks:
            f.write(t)


def tempo_event(tick, bpm):
    us = max(1, min(0xFFFFFF, round(60_000_000 / bpm)))
    return (tick, 0, b'\xff\x51\x03' + us.to_bytes(3, 'big'))


def timesig_event(tick, num, den):
    return (tick, 0, bytes([0xFF, 0x58, 4, num, int(math.log2(den)), 24, 8]))


# ---------------------------------------------------------------- .als parsing
def val(el, path, default=None, cast=float):
    e = el.find(path)
    if e is None or e.get('Value') is None:
        return default
    v = e.get('Value')
    if cast is bool:
        return v == 'true'
    return cast(v)


def decode_timesig(code):
    # Live encodes time signature as (numerator-1) + 99 * log2(denominator)
    code = int(code)
    return code % 99 + 1, 2 ** (code // 99)


def track_name(tr):
    return (val(tr, 'Name/UserName', '', str) or val(tr, 'Name/EffectiveName', '', str)
            or tr.tag)


def controller_map(tr):
    """PointeeId -> ('pb'|'at'|'cc', ccnum) for a track's MIDI controller targets.
    ControllerTargets.0 = pitch bend, .1 = channel pressure, .N = CC (N-2)."""
    m = {}
    mc = tr.find('.//MidiControllers')
    if mc is None:
        return m
    for ct in mc:
        mm = re.match(r'ControllerTargets\.(\d+)$', ct.tag)
        if not mm:
            continue
        idx = int(mm.group(1))
        kind = ('pb', None) if idx == 0 else ('at', None) if idx == 1 else ('cc', idx - 2)
        if kind[0] == 'cc' and not 0 <= kind[1] <= 127:
            continue
        m[ct.get('Id')] = kind
    return m


def clip_raw(clip, ctrl_map):
    notes = []
    for kt in clip.iterfind('Notes/KeyTracks/KeyTrack'):
        key = int(val(kt, 'MidiKey', 60))
        for n in kt.iterfind('Notes/MidiNoteEvent'):
            if n.get('IsEnabled') == 'false':
                continue
            notes.append((float(n.get('Time')), float(n.get('Duration')), key,
                          int(round(float(n.get('Velocity')))),
                          int(round(float(n.get('OffVelocity', 64))))))
    ctrls = []  # (time, kind, num, value)
    for env in clip.iterfind('Envelopes/Envelopes/ClipEnvelope'):
        kind = ctrl_map.get(env.find('EnvelopeTarget/PointeeId').get('Value'))
        if not kind:
            continue  # device-parameter envelope, not MIDI data
        for ev in env.iterfind('Automation/Events/*'):
            t = float(ev.get('Time'))
            ctrls.append((max(t, -1e9), kind[0], kind[1], float(ev.get('Value'))))
    return notes, ctrls


def render_clip(clip, ctrl_map, arrangement):
    """Return notes/ctrls in 'output beats' (0 = start of what plays).
    For arrangement clips: the visible region, honoring loop + start offset.
    For session clips: one pass of the loop (or start->end marker)."""
    notes, ctrls = clip_raw(clip, ctrl_map)
    ls_ = val(clip, 'Loop/LoopStart', 0.0)
    le = val(clip, 'Loop/LoopEnd', 0.0)
    loop_on = val(clip, 'Loop/LoopOn', False, bool)
    start = ls_ + val(clip, 'Loop/StartRelative', 0.0)
    if arrangement:
        length = val(clip, 'CurrentEnd', 0.0) - val(clip, 'CurrentStart', 0.0)
    else:
        start = ls_
        length = le - ls_

    # Segments: (content_from, content_to, output_offset)
    segs = []
    if loop_on and le > ls_:
        pos, c = 0.0, start
        while pos < length - 1e-9 and len(segs) < 10000:
            end_c = le if c < le else c + (length - pos)
            take = min(end_c - c, length - pos)
            if take <= 1e-9:
                c = ls_
                continue
            segs.append((c, c + take, pos - c))
            pos += take
            c = ls_
    else:
        segs.append((start, start + length, -start))

    out_n, out_c = [], []
    for a, b, off in segs:
        for t, d, k, v, ov in notes:
            if a - 1e-9 <= t < b - 1e-9:
                out_n.append((t + off, min(t + d, b) - t, k, v, ov))
        for t, kind, num, value in ctrls:
            if a - 1e-9 <= t < b - 1e-9:
                out_c.append((t + off, kind, num, value))
        # value of each controller at segment start (envelopes are step/linear;
        # we take the last breakpoint at or before 'a')
        last = {}
        for t, kind, num, value in sorted(ctrls):
            if t <= a + 1e-9:
                last[(kind, num)] = value
        for (kind, num), value in last.items():
            out_c.append((a + off, kind, num, value))
    return out_n, out_c, length


def midi_events(notes, ctrls, offset_beats, channel=0, end_beats=None):
    """Convert beat-based notes/ctrls into SMF events. Fixes same-pitch overlaps."""
    ev = []
    by_key = {}
    for t, d, k, v, ov in notes:
        by_key.setdefault(k, []).append([t + offset_beats, d])
    for k, lst in by_key.items():
        lst.sort()
        for i, (t, d) in enumerate(lst):
            if i + 1 < len(lst) and t + d > lst[i + 1][0]:
                lst[i][1] = max(lst[i + 1][0] - t, 1 / PPQ)
    note_meta = {}
    for t, d, k, v, ov in notes:
        note_meta.setdefault((k, round(t + offset_beats, 9)), (v, ov))
    for k, lst in by_key.items():
        for t, d in lst:
            v, ov = note_meta.get((k, round(t, 9)), (100, 64))
            on = round(t * PPQ)
            off = max(on + 1, round((t + d) * PPQ))
            ev.append((on, 2, bytes([0x90 | channel, k, max(1, min(127, v))])))
            ev.append((off, 1, bytes([0x80 | channel, k, max(0, min(127, ov))])))
    seen = set()
    for t, kind, num, value in ctrls:
        tick = round(max(0.0, t + offset_beats) * PPQ)
        key = (tick, kind, num)
        if key in seen:
            continue
        seen.add(key)
        if kind == 'cc':
            ev.append((tick, 0, bytes([0xB0 | channel, num, max(0, min(127, round(value)))])))
        elif kind == 'at':
            ev.append((tick, 0, bytes([0xD0 | channel, max(0, min(127, round(value)))])))
        elif kind == 'pb':
            pb = max(0, min(16383, round(value) + 8192))
            ev.append((tick, 0, bytes([0xE0 | channel, pb & 0x7F, pb >> 7])))
    return ev


def tempo_map(liveset):
    main = liveset.find('MainTrack')
    if main is None:
        main = liveset.find('MasterTrack')
    bpm = val(main, './/Tempo/Manual', 120.0)
    ts_code = val(main, './/TimeSignature/Manual', 201, int)
    tempo_id = main.find('.//Tempo/AutomationTarget').get('Id')
    ts_el = main.find('.//TimeSignature/AutomationTarget')
    ts_id = ts_el.get('Id') if ts_el is not None else None
    tempo_pts, ts_pts = [], []
    for env in main.iterfind('AutomationEnvelopes/Envelopes/AutomationEnvelope'):
        pid = env.find('EnvelopeTarget/PointeeId').get('Value')
        evs = [(float(e.get('Time')), float(e.get('Value'))) for e in env.iterfind('Automation/Events/*')]
        if pid == tempo_id:
            tempo_pts = evs
        elif pid == ts_id:
            ts_pts = evs
    events = []
    if tempo_pts:
        # sort by time only: Live stores a tempo jump as two points at the same
        # time (old value, then new), and that order must be kept
        tempo_pts.sort(key=lambda p: p[0])
        prev = None
        for t, v in tempo_pts:
            t = max(t, 0.0)
            if prev and prev[1] != v and t > prev[0]:
                # Live ramps linearly between breakpoints: approximate in 1/8-beat steps
                steps = max(1, int((t - prev[0]) * 8))
                for s in range(1, steps):
                    tt = prev[0] + (t - prev[0]) * s / steps
                    events.append(tempo_event(round(tt * PPQ), prev[1] + (v - prev[1]) * s / steps))
            events.append(tempo_event(round(t * PPQ), v))
            prev = (t, v)
        bpm = tempo_pts[0][1]
    else:
        events.append(tempo_event(0, bpm))
    if ts_pts:
        for t, v in sorted(ts_pts):
            events.append(timesig_event(round(max(t, 0) * PPQ), *decode_timesig(v)))
    else:
        events.append(timesig_event(0, *decode_timesig(ts_code)))
    return events, bpm, decode_timesig(ts_pts[0][1] if ts_pts else ts_code)


def safe(name):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip().rstrip('.') or 'untitled'


def uniquify(names):
    seen, out = {}, []
    for n in names:
        seen[n] = seen.get(n, 0) + 1
    count = {}
    for n in names:
        if seen[n] > 1:
            count[n] = count.get(n, 0) + 1
            out.append(f'{n} {count[n]}')
        else:
            out.append(n)
    return out


def export_set(als_path, out_root, summary):
    set_name = os.path.splitext(os.path.basename(als_path))[0]
    liveset = ET.fromstring(gzip.open(als_path).read()).find('LiveSet')
    tm_events, bpm, (num, den) = tempo_map(liveset)
    midi_tracks = [t for t in liveset.find('Tracks') if t.tag == 'MidiTrack']
    if not midi_tracks:
        return
    names = uniquify([track_name(t) for t in midi_tracks])
    out_dir = os.path.join(out_root, safe(set_name))
    os.makedirs(out_dir, exist_ok=True)

    arr_tracks, take_tracks = [], []
    session_files = 0
    for tr, name in zip(midi_tracks, names):
        cmap = controller_map(tr)
        # ---- arrangement
        ev, n_notes, n_clips, end = [], 0, 0, 0.0
        arr = tr.find('DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events')
        for clip in (arr.findall('MidiClip') if arr is not None else []):
            if val(clip, 'Disabled', False, bool):
                continue
            notes, ctrls, length = render_clip(clip, cmap, arrangement=True)
            pos = val(clip, 'CurrentStart', float(clip.get('Time')))
            ev += midi_events(notes, ctrls, pos)
            n_notes += len(notes)
            n_clips += 1
            end = max(end, pos + length)
        if n_clips:
            arr_tracks.append(build_track(name, ev))
            summary.append([set_name, 'arrangement', name, '', n_clips, n_notes,
                            round(end, 2), round(bpm, 3), os.path.relpath(als_path)])
        # ---- take lanes
        for i, lane in enumerate(tr.iterfind('TakeLanes/TakeLanes/TakeLane'), 1):
            lane_name = val(lane, 'Name', '', str)
            lane_name = f'take {i}' if lane_name in ('', 'Lane') else f'take {i} ({lane_name})'
            ev, n_notes, n_clips = [], 0, 0
            for clip in lane.iterfind('ClipAutomation/Events/MidiClip'):
                notes, ctrls, length = render_clip(clip, cmap, arrangement=True)
                pos = val(clip, 'CurrentStart', float(clip.get('Time')))
                ev += midi_events(notes, ctrls, pos)
                n_notes += len(notes)
                n_clips += 1
            if n_notes:
                take_tracks.append(build_track(f'{name} - {lane_name}', ev))
                summary.append([set_name, 'take lane', name, lane_name, n_clips, n_notes,
                                '', round(bpm, 3), os.path.relpath(als_path)])
        # ---- session clips
        for s, slot in enumerate(tr.iterfind('DeviceChain/MainSequencer/ClipSlotList/ClipSlot'), 1):
            clip = slot.find('ClipSlot/Value/MidiClip')
            if clip is None:
                continue
            notes, ctrls, length = render_clip(clip, cmap, arrangement=False)
            clip_name = val(clip, 'Name', '', str)
            cnum, cden = num, den
            ts = clip.find('TimeSignature/TimeSignatures/RemoteableTimeSignature')
            if ts is not None:
                cnum, cden = int(val(ts, 'Numerator', 4)), int(val(ts, 'Denominator', 4))
            conductor = build_track(set_name, [tempo_event(0, bpm), timesig_event(0, cnum, cden)])
            body = build_track(clip_name or name, midi_events(notes, ctrls, 0))
            sess_dir = os.path.join(out_dir, 'session clips')
            os.makedirs(sess_dir, exist_ok=True)
            fname = safe(f'{name} - slot {s:02d}' + (f' - {clip_name}' if clip_name else '')) + '.mid'
            write_smf(os.path.join(sess_dir, fname), [conductor, body])
            session_files += 1
            summary.append([set_name, 'session clip', name, f'slot {s}: {clip_name}', 1, len(notes),
                            round(length, 2), round(bpm, 3), os.path.relpath(als_path)])

    conductor = build_track(set_name, tm_events)
    if arr_tracks:
        write_smf(os.path.join(out_dir, safe(set_name) + '.mid'), [conductor] + arr_tracks)
    if take_tracks:
        write_smf(os.path.join(out_dir, safe(set_name) + ' - takes.mid'), [conductor] + take_tracks)
    print(f'{set_name}: {len(arr_tracks)} arrangement tracks, {len(take_tracks)} take lanes, '
          f'{session_files} session clips, tempo {bpm:.2f}, {num}/{den}')


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if len(args) != 2:
        print(__doc__)
        sys.exit(1)
    src, out = map(os.path.abspath, args)
    include_backups = '--include-backups' in sys.argv
    os.makedirs(out, exist_ok=True)
    summary = []
    os.chdir(src)
    for dirpath, dirnames, filenames in os.walk('.'):
        if os.path.abspath(dirpath).startswith(out):
            dirnames[:] = []
            continue
        if not include_backups:
            dirnames[:] = [d for d in dirnames if d.lower() != 'backup']
        dirnames.sort()
        for fn in sorted(filenames):
            if fn.lower().endswith('.als'):
                path = os.path.join(dirpath, fn)
                try:
                    export_set(path, out, summary)
                except Exception as e:  # keep going on a broken set
                    print(f'!! {path}: {e}')
    with open(os.path.join(out, 'summary.csv'), 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['set', 'where', 'track', 'lane/slot', 'clips', 'notes', 'length (beats)', 'tempo', 'als file'])
        w.writerows(summary)
    print(f'\nWrote {out}')


if __name__ == '__main__':
    main()
