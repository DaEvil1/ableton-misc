"""What FirstLoop leaves in the arrangement when Arrangement Record runs.

    python tools/arrangement_test.py --test-set               all cases
    python tools/arrangement_test.py --test-set takes         one of them

Like live_test.py (same LiveProbe, same --track), but with Arrangement
Record on: it records takes, redoes and deletes some, closes a loop, makes
a layer, deletes session clips, and then reads the arrangement back: which
clips are there, where the gaps are, whether their audio files exist, and
whether the tempo change was recorded. It deletes the arrangement's clips
before each case, so use a test set. The last case's arrangement is left
for you to look at in Live.
"""
import argparse
import os
import sys
import time

from live_test import Probe, Case as _Case, track_of, clip_on, wait_for, recording, LOOP_SECS


class Case(_Case):
    last = None                 # the case being run, for its notes if it fails

    def __init__(self, name):
        _Case.__init__(self, name)
        Case.last = self

GAP = 0.05          # beats; less than this between clips is no gap


def now(p):
    return p.r('state')['song_time']


def gaps(clips, start, end):
    # the stretches of [start, end] that no arrangement clip covers
    out, at = [], start
    for c in sorted(clips, key=lambda c: c['start']):
        if c['start'] > at + GAP and c['start'] < end:
            out.append((at, min(c['start'], end)))
        at = max(at, c['end'])
    if at < end - GAP:
        out.append((at, end))
    return out


def in_window(clips, start, end):
    # earlier cases' clips stay in the arrangement (and its take lanes); each
    # case only looks at its own stretch of time
    return [c for c in clips if c['end'] > start - 0.5 and c['start'] < end + 0.5]


def describe(track_state, start=-1e9, end=1e9):
    lines = ['%-28s %7.2f - %7.2f%s%s' % (c['name'][:28], c['start'], c['end'],
                                         '  muted' if c.get('muted') else '',
                                         '' if not c.get('file') or os.path.exists(c['file']) else '  FILE MISSING')
             for c in sorted(in_window(track_state['arrangement'], start, end), key=lambda c: c['start'])]
    for lane in track_state.get('take_lanes') or []:
        mine = [c for c in lane['clips'] if c[1] > start - 0.5 and c[0] < end + 0.5]
        lines.append('take lane %r: %s' % (lane['name'], ['%.2f-%.2f %s' % tuple(c) for c in mine]))
    return lines


def check_arrangement(p, case, track, start, end, events, allow=()):
    st = p.r('state')
    t = track_of(st, track)
    case.notes.append('events (beats): ' + ', '.join('%s %.2f' % e for e in events))
    case.notes.append('arrangement of "%s":' % track)
    case.notes.extend('  ' + line for line in describe(t, start, end))
    clips = in_window(t['arrangement'], start, end)
    case.check(clips, 'the arrangement has clips on "%s"' % track)
    missing = [c['file'] for c in clips if c.get('file') and not os.path.exists(c['file'])]
    case.check(not missing, 'every audio file exists (%d missing)' % len(missing))
    holes = gaps(clips, start, end)
    # the stretch that moving bar 1 skips is never recorded: allowed
    bad = [h for h in holes if not any(a - 0.5 <= h[0] and h[1] <= b + 0.5 for a, b in allow)]
    case.check(not bad, 'no gaps from %.2f to %.2f but the skipped %s (%s)'
               % (start, end, ', '.join('%.2f-%.2f' % a for a in allow) or 'nothing',
                  ', '.join('%.2f-%.2f' % h for h in holes) or 'none'))
    return st, holes


def close_first_loop(p):
    before = now(p)
    m = p.r('press', pad='A16')
    after = now(p)
    return m, before, after


def tempo_seen(p, start, secs):
    # play the arrangement from beat start and note the tempo as it plays
    p.r('stop')
    time.sleep(0.3)
    p.r('play_arrangement', at=max(0.0, start))
    time.sleep(0.3)
    seen = []
    end = time.time() + secs
    while time.time() < end:
        st = p.r('state')
        seen.append((round(st['song_time'], 2), round(st['tempo'], 2)))
        time.sleep(0.25)
    p.r('stop')
    return seen


def tempo_recorded(p, case, before, close, after_tempo):
    seen = tempo_seen(p, close - 6.0, 6.0)
    early = [t for b, t in seen if b < close - 0.5]
    late = [t for b, t in seen if b > close + 0.5]
    case.notes.append('tempo while playing the arrangement back (beat, BPM): %s' % seen[::3])
    case.check(early and late and abs(early[0] - before) < 1.0 and abs(late[-1] - after_tempo) < 1.0,
               'the tempo change is in the arrangement (%.2f before the close, %.2f after)'
               % (early[0] if early else -1, late[-1] if late else -1))


# --------------------------------------------------------------- the cases --
def case_takes(p, track):
    case = Case('tries, a redo, a deleted take, then a loop played once and deleted')
    p.r('tempo', bpm=150.0)
    p.r('select', track=track)
    p.r('arrange', on=True)
    ev = [('arrangement record', now(p))]
    time.sleep(2.0)                                     # playing before the first loop
    p.r('press', pad='A16'); ev.append(('take 1', now(p)))
    time.sleep(2.5)
    p.r('press', pad='A15'); ev.append(('redo: take 2', now(p)))
    time.sleep(2.5)
    p.r('delete_clip', track=track); ev.append(('take 2 deleted', now(p)))
    time.sleep(1.5)
    p.r('press', pad='A16'); ev.append(('take 3', now(p)))
    time.sleep(LOOP_SECS)
    m, before, after = close_first_loop(p)
    ev += [('close', before), ('bar 1 moved to', after)]
    case.notes.append(m)
    st = p.r('state')
    tempo = st['tempo']
    case.check(clip_on(st, track) is not None, 'the loop is in the session')
    time.sleep(LOOP_SECS + 1.0)                         # it plays once
    p.r('delete_clip', track=track); end = now(p); ev.append(('loop deleted', end))
    time.sleep(2.0)
    p.r('arrange', on=False); ev.append(('arrangement record off', now(p)))
    p.r('stop')
    # the track is armed by the first press: from there on, all of it
    check_arrangement(p, case, track, dict(ev)['take 1'] + 0.3, end, ev, allow=[(before, after)])
    if p.r('state')['tempo'] and abs(tempo - 150.0) > 2.0:
        tempo_recorded(p, case, 150.0, before, tempo)
    return case


def case_layer(p, track):
    case = Case('a layer: the original keeps its arrangement, the copy gets only the layer')
    p.r('tempo', bpm=120.0)
    p.r('select', track=track)
    p.r('arrange', on=True)
    ev = [('arrangement record', now(p))]
    time.sleep(1.0)
    p.r('press', pad='A16'); ev.append(('first loop', now(p)))
    time.sleep(LOOP_SECS)
    m, before, after = close_first_loop(p)
    ev += [('close', before), ('bar 1 moved to', after)]
    time.sleep(2.0)
    p.r('select', track=track)
    pressed = now(p)
    m = p.r('press', pad='A16')
    layer = p.r('state')['selected_track']
    case.check(layer != track, 'the layer is on a new track (%r)' % layer)
    lanes = track_of(p.r('state'), layer)['take_lanes']
    copied = sum(len(lane['clips']) for lane in lanes)
    if copied:      # Live doesn't let a script delete take lane clips (tried: lanes case)
        case.notes.append('known: the copy keeps %d clips of the original in its take lanes '
                          '(hidden unless its take lanes are shown; they do not play)' % copied)
    wait_for(p, 'the layer to start recording', lambda st: recording(st, layer))
    ev.append(('layer records', now(p)))
    time.sleep(4.5)
    p.r('press', pad='A16')
    wait_for(p, 'the layer to stop recording', lambda st: not recording(st, layer))
    ev.append(('layer closed', now(p)))
    time.sleep(4.0)
    p.r('delete_clip', track=layer); end = now(p); ev.append(('layer deleted', end))
    time.sleep(1.0)
    p.r('arrange', on=False)
    p.r('stop')
    check_arrangement(p, case, track, ev[0][1] + 0.5, end, ev, allow=[(before, after)])
    st = p.r('state')
    lt = track_of(st, layer)
    case.notes.append('arrangement of "%s":' % layer)
    case.notes.extend('  ' + line for line in describe(lt, ev[0][1], end))
    rec = dict(ev)['layer records']
    early = [c for c in in_window(lt['arrangement'], ev[0][1], end) if c['start'] < pressed - 0.5]
    case.check(not early, 'the layer track has nothing from before the layer (%d clips)' % len(early))
    case.check(any(c['end'] > rec + 1.0 for c in lt['arrangement']), 'the layer track has the layer')
    holes = gaps(in_window(lt['arrangement'], rec, end), rec + 0.5, end)
    case.check(not holes, 'the layer track has it all, recording and playing (gaps %s)'
               % (', '.join('%.2f-%.2f' % h for h in holes) or 'none'))
    return case


def case_other_track(p, track):
    case = Case('a loop on another, unarmed track (it waits for the bar line)')
    st = p.r('state')
    other = next((t['name'] for t in st['tracks'] if t['name'] != track and 'FP-90X' in t['name']
                  and not t['name'].endswith("'s")), None)
    if other is None:
        case.fails.append('no second FP-90X track to try it on')
        return case
    p.r('track', track=other, key='arm', value=False)
    case.notes.append('the other track: %s' % other)
    p.r('tempo', bpm=120.0)
    p.r('select', track=track)
    p.r('arrange', on=True)
    ev = [('arrangement record', now(p))]
    time.sleep(1.0)
    p.r('press', pad='A16'); ev.append(('first loop', now(p)))
    time.sleep(LOOP_SECS)
    m, before, after = close_first_loop(p)
    ev += [('close', before), ('bar 1 moved to', after)]
    time.sleep(1.0)
    p.r('select', track=other)
    m = p.r('press', pad='A16')
    case.check('recording on "%s"' % other in m, 'records on "%s" (%r)' % (other, m))
    t = track_of(p.r('state'), other)
    case.notes.append('after the press: arm %s, fired slot %s, monitoring %s, clips %s'
                      % (t['arm'], t['fired_slot'], t['monitoring'], t['clips']))
    wait_for(p, 'it to start recording', lambda st: recording(st, other))
    ev.append(('records', now(p)))
    time.sleep(4.5)
    p.r('press', pad='A16')
    wait_for(p, 'it to stop recording', lambda st: not recording(st, other))
    ev.append(('closed', now(p)))
    time.sleep(4.0)
    end = now(p); ev.append(('end', end))
    p.r('arrange', on=False)
    p.r('stop')
    rec = dict(ev)['records']
    check_arrangement(p, case, other, rec + 0.3, end, ev)
    p.r('track', track=other, key='arm', value=False)
    return case


def case_no_grid(p, track):
    case = Case('the first loop with "move bar 1" off (is a gap from moving bar 1?)')
    old = p.r('setting', key='align_grid', value=False)
    try:
        p.r('tempo', bpm=150.0)
        p.r('select', track=track)
        p.r('arrange', on=True)
        ev = [('arrangement record', now(p))]
        time.sleep(2.0)
        p.r('press', pad='A16'); ev.append(('first loop', now(p)))
        time.sleep(LOOP_SECS)
        m, before, after = close_first_loop(p)
        ev += [('close', before), ('after', after)]
        time.sleep(6.0)
        end = now(p); ev.append(('end', end))
        p.r('arrange', on=False)
        p.r('stop')
        check_arrangement(p, case, track, ev[0][1] + 0.5, end, ev)
    finally:
        p.r('setting', key='align_grid', value=old)
    return case


# ------------------------------------------- Live alone (FirstLoop idle) --
def snapshot(p, case, track, label, start):
    st = p.r('state')
    t = track_of(st, track)
    case.notes.append('%s (beat %.2f, arm %s, playing slot %s):' % (label, st['song_time'], t['arm'], t['playing_slot']))
    case.notes.extend('    ' + line for line in describe(t, start, st['song_time']))
    return st


def slot_clip(st, track, slot=0):
    t = track_of(st, track)
    for c in t['clips']:
        if c['slot'] == slot:
            return c
    return None


def case_live_basics(p, track):
    # what Arrangement Record keeps of an armed track, a session recording,
    # a session clip playing (armed and not) and a deleted session clip;
    # launches wait for the launch quantization line, so each step waits for
    # Live to have done it
    case = Case('Live alone: what Arrangement Record keeps')
    p.r('tempo', bpm=120.0)
    p.r('track', track=track, key='arm', value=False)
    st = p.r('state')
    case.notes.append('automation arm %s, arrangement overdub %s, session record %s, quantization %s'
                      % (st['automation_arm'], st['arrangement_overdub'], st['session_record'],
                         st['clip_trigger_quantization']))
    p.r('arrange', on=True)
    t0 = now(p)
    try:
        time.sleep(2.0); snapshot(p, case, track, '1 not armed', t0)
        p.r('track', track=track, key='arm', value=True)
        time.sleep(3.0); snapshot(p, case, track, '2 armed while recording', t0)
        p.r('fire', track=track, slot=0)
        wait_for(p, 'slot 1 to record', lambda st: (slot_clip(st, track) or {}).get('is_recording'))
        time.sleep(4.0); snapshot(p, case, track, '3 session recording in slot 1', t0)
        p.r('fire', track=track, slot=0)
        wait_for(p, 'slot 1 to play', lambda st: not (slot_clip(st, track) or {}).get('is_recording', True))
        time.sleep(4.0); snapshot(p, case, track, '4 that clip playing, armed', t0)
        p.r('track', track=track, key='arm', value=False)
        time.sleep(4.0); snapshot(p, case, track, '5 playing, not armed', t0)
        p.r('fire', track=track, slot=0)
        time.sleep(9.0); snapshot(p, case, track, '6 launched again, not armed', t0)
        p.r('delete_clip', track=track, slot=0)
        time.sleep(2.0); snapshot(p, case, track, '7 the playing clip deleted', t0)
    except Exception as e:
        case.fails.append('error: %s' % e)
    p.r('arrange', on=False)
    p.r('stop')
    snapshot(p, case, track, '8 Arrangement Record off, stopped', t0)
    return case


def case_live_restart(p, track):
    # Arrangement Record switched on with an armed track and a playing
    # session clip already going
    case = Case('Live alone: Arrangement Record turned on with things already going')
    p.r('tempo', bpm=120.0)
    p.r('track', track=track, key='arm', value=True)
    st = p.r('state')
    p.r('play_arrangement', at=st['song_time'] + 4.0)
    p.r('fire', track=track, slot=0)              # session recording, not arrangement
    time.sleep(4.0)
    p.r('fire', track=track, slot=0)              # now playing
    time.sleep(1.0)
    p.r('song', key='record_mode', value=True)
    t0 = now(p)
    time.sleep(4.0); snapshot(p, case, track, '1 armed, clip playing, then Arrangement Record on', t0)
    p.r('fire', track=track, slot=0)
    time.sleep(4.0); snapshot(p, case, track, '2 the clip launched again', t0)
    p.r('track', track=track, key='arm', value=False)
    p.r('track', track=track, key='arm', value=True)
    time.sleep(3.0); snapshot(p, case, track, '3 arm off and on again', t0)
    p.r('fire', track=track, slot=-1)
    time.sleep(3.0); snapshot(p, case, track, '4 the track stopped, still armed', t0)
    p.r('arrange', on=False)
    p.r('stop')
    return case


def case_live_tempo(p, track):
    # which tempo changes during Arrangement Record end up in the arrangement
    case = Case('Live alone: tempo changes while Arrangement Record runs')
    arm0 = p.r('state')['automation_arm']
    p.r('tempo', bpm=120.0)
    p.r('song', key='session_automation_record', value=False)
    p.r('arrange', on=True)
    t0 = now(p)
    time.sleep(3.0)
    p.r('tempo', bpm=100.0); t1 = now(p)
    time.sleep(3.0)
    p.r('song', key='session_automation_record', value=True)
    p.r('tempo', bpm=90.0); t2 = now(p)
    time.sleep(3.0)
    t3 = now(p)
    p.r('arrange', on=False)
    p.r('stop')
    p.r('song', key='session_automation_record', value=arm0)
    case.notes.append('120 at %.2f, 100 (automation arm off) at %.2f, 90 (automation arm on) at %.2f, end %.2f'
                      % (t0, t1, t2, t3))
    seen = tempo_seen(p, t0 + 0.5, 9.0)
    case.notes.append('played back (beat, BPM): %s' % seen[::2])

    def at(b):
        near = [t for bb, t in seen if bb > b]
        return near[0] if near else None
    case.notes.append('before 100: %s, between: %s, after 90: %s' % (at(t0 + 1), at(t1 + 1), at(t2 + 1)))
    return case


def case_live_jump(p, track):
    # FirstLoop moves bar 1 by jumping the song position forward; which way
    # of jumping keeps Arrangement Record going?
    case = Case('Live alone: jumping the song position while Arrangement Record runs')
    p.r('tempo', bpm=120.0)
    p.r('track', track=track, key='arm', value=True)
    st = p.r('state')
    p.r('play_arrangement', at=st['song_time'] + 8.0)
    p.r('fire', track=track, slot=0)
    wait_for(p, 'slot 1 to record', lambda st: (slot_clip(st, track) or {}).get('is_recording'))
    time.sleep(3.0)
    p.r('fire', track=track, slot=0)
    wait_for(p, 'slot 1 to play', lambda st: not (slot_clip(st, track) or {}).get('is_recording', True))
    p.r('track', track=track, key='arm', value=False)

    def jump():
        t = now(p)
        p.r('song', key='current_song_time', value=float(int(t / 4.0) + 1) * 4.0)
        return t

    def toggle():
        p.r('song', key='record_mode', value=False)
        p.r('song', key='record_mode', value=True)

    variants = [('jump only', [jump]),
                ('jump, then launch the clip again', [jump, lambda: p.r('fire', track=track, slot=0)]),
                ('jump, then Arrangement Record off and on', [jump, toggle]),
                ('tempo 100, jump, Arrangement Record off and on',
                 [lambda: p.r('tempo', bpm=100.0), jump, toggle]),
                ('Arrangement Record off, jump, on', [lambda: p.r('song', key='record_mode', value=False),
                                                      jump, lambda: p.r('song', key='record_mode', value=True)])]
    for name, steps in variants:
        p.r('tempo', bpm=120.0)
        p.r('song', key='record_mode', value=True)
        t0 = now(p)
        time.sleep(3.0)
        t1 = now(p)
        for step in steps:
            step()
        t2 = now(p)
        time.sleep(4.0)
        t3 = now(p)
        p.r('song', key='record_mode', value=False)
        time.sleep(0.5)
        st = p.r('state')
        t = track_of(st, track)
        clips = in_window(t['arrangement'], t0, t3)
        holes = gaps(clips, t0 + 0.5, t3)
        case.notes.append('%s: recorded %.2f, jump at %.2f to %.2f, end %.2f; clips %s; gaps %s'
                          % (name, t0, t1, t2, t3,
                             ['%.2f-%.2f' % (c['start'], c['end']) for c in sorted(clips, key=lambda c: c['start'])],
                             ['%.2f-%.2f' % h for h in holes] or 'none'))
        if 'tempo' in name:
            seen = tempo_seen(p, t1 - 2.0, 4.0)
            case.notes.append('   tempo played back: %s' % seen[::2])
            p.r('play_arrangement', at=now(p) + 16.0)
            p.r('fire', track=track, slot=0)
            time.sleep(2.0)
        else:
            p.r('song', key='current_song_time', value=t3 + 8.0)
            time.sleep(1.0)
    p.r('stop')
    return case


def case_live_arm(p, track):
    # FirstLoop arms the track and starts recording on it at once; does
    # Arrangement Record keep that, and what makes it?
    case = Case('Live alone: arming a track and recording on it at once')
    tracks = [t['name'] for t in p.r('state')['tracks']]
    arm = {'cmd': 'track', 'args': {'track': track, 'key': 'arm', 'value': True}}
    fire = {'cmd': 'fire', 'args': {'track': track, 'slot': 0}}
    off = {'cmd': 'song', 'args': {'key': 'record_mode', 'value': False}}
    on = {'cmd': 'song', 'args': {'key': 'record_mode', 'value': True}}
    variants = [('arm and record at once', [[arm, fire]]),
                ('arm, record, Arrangement Record off and on, at once', [[arm, fire, off, on]]),
                ('arm, then record a moment later', [[arm], [fire]]),
                ('arm and record, Arrangement Record off and on a moment later', [[arm, fire], [off, on]])]
    for name, steps in variants:
        p.r('clear', keep=tracks)
        p.r('track', track=track, key='arm', value=False)
        p.r('play_arrangement', at=p.r('state')['song_time'] + 8.0)
        p.r('song', key='record_mode', value=True)
        time.sleep(2.0)
        t1 = now(p)
        for i, batch in enumerate(steps):
            if i:
                time.sleep(0.3)
            p.r('batch', cmds=batch)
        try:
            wait_for(p, 'slot 1 to record', lambda st: (slot_clip(st, track) or {}).get('is_recording'))
        except RuntimeError as e:
            case.notes.append('%s: %s' % (name, e))
            continue
        t2 = now(p)
        time.sleep(4.0)
        p.r('fire', track=track, slot=0)        # stop recording, play
        time.sleep(4.0)
        t3 = now(p)
        p.r('song', key='record_mode', value=False)
        time.sleep(0.5)
        t = track_of(p.r('state'), track)
        clips = in_window(t['arrangement'], t1, t3)
        holes = gaps(clips, t2 + 0.3, t3)
        case.check(not holes, '%s: recording from %.2f kept, playing to %.2f (clips %s, gaps %s)'
                   % (name, t2, t3, ['%.2f-%.2f %s' % (c['start'], c['end'], c['name'])
                                     for c in sorted(clips, key=lambda c: c['start'])],
                      ['%.2f-%.2f' % h for h in holes] or 'none'))
    p.r('stop')
    return case


def case_live_arm_now(p, track):
    # the same with launch quantization None, as for FirstLoop's first loop:
    # the recording starts at once
    case = Case('Live alone: arming a track and recording on it at once, no launch quantization')
    tracks = [t['name'] for t in p.r('state')['tracks']]
    q0 = p.r('state')['clip_trigger_quantization']
    arm = {'cmd': 'track', 'args': {'track': track, 'key': 'arm', 'value': True}}
    fire = {'cmd': 'fire', 'args': {'track': track, 'slot': 0}}
    off = {'cmd': 'song', 'args': {'key': 'record_mode', 'value': False}}
    on = {'cmd': 'song', 'args': {'key': 'record_mode', 'value': True}}
    qn = {'cmd': 'quantization', 'args': {'name': 'q_no_q'}}
    variants = [('armed before, record', 'armed', [[fire]]),
                ('arm and record at once', 'q', [[arm, fire]]),
                ('quantization None, arm and record at once', '', [[qn, arm, fire]]),
                ('arm, then record a moment later', 'q', [[arm], [fire]]),
                ('arm and record, then Arrangement Record off and on a moment later', 'q', [[arm, fire], [off, on]])]
    for name, pre, steps in variants:
        p.r('clear', keep=tracks)
        p.r('track', track=track, key='arm', value=pre == 'armed')
        p.r('quantization', name='q_no_q' if pre else 'q_4_bars')
        p.r('play_arrangement', at=p.r('state')['song_time'] + 8.0)
        p.r('song', key='record_mode', value=True)
        time.sleep(2.0)
        t1 = now(p)
        for i, batch in enumerate(steps):
            if i:
                time.sleep(0.3)
            p.r('batch', cmds=batch)
        try:
            wait_for(p, 'slot 1 to record', lambda st: (slot_clip(st, track) or {}).get('is_recording'), secs=6.0)
        except RuntimeError as e:
            case.check(False, '%s: %s' % (name, e))
            continue
        t2 = now(p)
        time.sleep(4.0)
        still = (slot_clip(p.r('state'), track) or {}).get('is_recording')
        p.r('fire', track=track, slot=0)        # stop recording, play
        time.sleep(4.0)
        t3 = now(p)
        p.r('song', key='record_mode', value=False)
        time.sleep(0.5)
        t = track_of(p.r('state'), track)
        clips = in_window(t['arrangement'], t1, t3)
        holes = gaps(clips, t1 + 0.6, t3)
        case.check(not holes and still, '%s: pressed %.2f, recording %.2f, still recording 4 s later: %s; to %.2f '
                   '(clips %s, gaps %s)'
                   % (name, t1, t2, still, t3, ['%.2f-%.2f %s' % (c['start'], c['end'], c['name'])
                                                for c in sorted(clips, key=lambda c: c['start'])],
                      ['%.2f-%.2f' % h for h in holes] or 'none'))
    p.r('stop')
    p.r('quantization', name=q0)
    return case


def case_live_arm_ways(p, track):
    # ways round it: start recording a little after arming, or arm and
    # record with Arrangement Record off and switch it on a little later
    case = Case('Live alone: ways to arm a track and record at once with Arrangement Record on')
    tracks = [t['name'] for t in p.r('state')['tracks']]
    q0 = p.r('state')['clip_trigger_quantization']
    T = {'cmd': 'time'}
    arm = {'cmd': 'track', 'args': {'track': track, 'key': 'arm', 'value': True}}
    fire = {'cmd': 'fire', 'args': {'track': track, 'slot': 0}}
    off = {'cmd': 'song', 'args': {'key': 'record_mode', 'value': False}}
    on = {'cmd': 'song', 'args': {'key': 'record_mode', 'value': True}}
    variants = [('Arrangement Record off, arm, record, on, all at once', [T, off, arm, fire, on], 10, [T]),
                ('arm, record 10 ms later', [T, arm], 10, [T, fire]),
                ('arm, record 30 ms later', [T, arm], 30, [T, fire]),
                ('arm, record 100 ms later', [T, arm], 100, [T, fire]),
                ('Arrangement Record off, arm, record; on 10 ms later', [T, off, arm, fire], 10, [T, on]),
                ('Arrangement Record off, arm, record; on 100 ms later', [T, off, arm, fire], 100, [T, on])]
    for name, first, ms, then in variants:
        p.r('clear', keep=tracks)
        p.r('track', track=track, key='arm', value=False)
        p.r('quantization', name='q_no_q')
        p.r('play_arrangement', at=p.r('state')['song_time'] + 8.0)
        p.r('song', key='record_mode', value=True)
        time.sleep(2.0)
        t0 = p.r('batch', cmds=first)[0]
        p.r('later', ms=ms, cmds=then)
        time.sleep(0.5)
        later = p.r('later_result') or {}
        try:
            wait_for(p, 'slot 1 to record', lambda st: (slot_clip(st, track) or {}).get('is_recording'), secs=6.0)
        except RuntimeError as e:
            case.check(False, '%s: %s (later: %s)' % (name, e, later))
            continue
        time.sleep(4.0)
        st = p.r('state')
        still = (slot_clip(st, track) or {}).get('is_recording')
        p.r('fire', track=track, slot=0)        # stop recording, play
        time.sleep(4.0)
        t3 = now(p)
        p.r('song', key='record_mode', value=False)
        time.sleep(0.5)
        t = track_of(p.r('state'), track)
        clips = sorted(in_window(t['arrangement'], t0 - 2.0, t3), key=lambda c: c['start'])
        holes = gaps(clips, t0 + 0.05, t3)
        # where the session clip's copy starts: Live names it after the clip
        sess = [c for c in clips if c['name'] != track]
        late_ms = (sess[0]['start'] - t0) * 60000.0 / st['tempo'] if sess else None
        case.check(still and sess, '%s: armed at %.3f, then at %s; the take starts %s ms after the arm; '
                   'still recording 4 s later: %s (clips %s, gaps %s)'
                   % (name, t0, later.get('time'), '%.0f' % late_ms if late_ms is not None else '?', still,
                      ['%.3f-%.3f %s' % (c['start'], c['end'], c['name']) for c in clips],
                      ['%.3f-%.3f' % h for h in holes] or 'none'))
    p.r('stop')
    p.r('quantization', name=q0)
    return case


def case_lanes(p, track):
    case = Case("Live alone: can a script empty a track's take lanes?")
    res = p.r('clear_lanes', track=track)
    case.notes.append('take lane API: %s' % res['lane_api'])
    case.notes.append('tried: %s' % res['tried'][:6])
    left = sum(len(lane['clips']) for lane in res['left'])
    case.check(not left, 'the take lanes are empty (%d clips left)' % left)
    return case


CASES = {'live_basics': case_live_basics, 'live_restart': case_live_restart, 'live_tempo': case_live_tempo,
         'live_jump': case_live_jump, 'live_arm': case_live_arm, 'live_arm_now': case_live_arm_now, 'live_arm_ways': case_live_arm_ways, 'lanes': case_lanes, 'takes': case_takes, 'layer': case_layer, 'other_track': case_other_track, 'no_grid': case_no_grid}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cases', nargs='*', help='any of: ' + ', '.join(CASES))
    ap.add_argument('--track', default='FP-90X')
    ap.add_argument('--test-set', action='store_true', help='Live has a test set open: clips may be deleted')
    ap.add_argument('--api', action='store_true', help="print the names Live's Python API offers and stop")
    a = ap.parse_args()
    if a.api:
        import json
        print(json.dumps(Probe().r('api'), indent=1))
        return
    if not a.test_set:
        sys.exit('the cases delete clips (the arrangement\'s too): open a test set in Live and add --test-set')
    p = Probe()
    st = p.r('state')
    if 'record_mode' not in st:
        sys.exit('LiveProbe is the old one: restart Live so it loads the new one')
    tracks = [t['name'] for t in st['tracks']]
    track = next((t for t in tracks if a.track.lower() in t.lower()), None)
    if track is None:
        sys.exit('no track like %r in %s' % (a.track, tracks))
    results = []
    for name in a.cases or list(CASES):
        p.r('clear', keep=tracks, arrangement=True)
        p.r('select', track=track)
        time.sleep(1.0)
        print('-- %s' % name, flush=True)
        Case.last = None
        try:
            case = CASES[name](p, track)
        except Exception as e:
            case = Case.last or Case(name)
            case.fails.append('error: %s' % e)
            st = p('state')
            case.notes.append('FirstLoop says %r' % (st['firstloop'] or {}).get('message'))
            p.r('arrange', on=False)
        results.append(case)
        print('   %s: %s' % ('PASS' if not case.fails else 'FAIL', case.name))
        for f in case.fails:
            print('   x %s' % f)
        for n in case.notes:
            print('     %s' % n)
    p.r('clear', keep=tracks)       # the session's clips; the arrangement stays to look at
    p.r('tempo', bpm=120.0)
    bad = [c for c in results if c.fails]
    print('\n%d of %d cases passed' % (len(results) - len(bad), len(results)))
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
