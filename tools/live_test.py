"""Try FirstLoop in a running Live, through the LiveProbe control surface.

    python tools/live_test.py --test-set                 all cases
    python tools/live_test.py --test-set slower delete   some of them
    python tools/live_test.py --state                    what Live has now

LiveProbe (tools/liveprobe) must be chosen as a control surface in Live,
next to FirstLoop. The cases record on one track (--track, default the
first track whose name has "FP-90X"), delete clips and the layer tracks
they make, and change the tempo: run them in a test set, not a song you
care about (--test-set says you are). Whatever comes in on the track's
input is recorded; silence is fine for checking timing and warp markers.
"""
import argparse
import json
import math
import os
import sys
import tempfile
import time

PROBE_DIR = os.path.join(tempfile.gettempdir(), 'FirstLoopProbe')
LOOP_SECS = 8.0         # 4 bars at 120 BPM
_n = [0]


class Probe:
    def __init__(self):
        if not os.path.exists(os.path.join(PROBE_DIR, 'ready.json')):
            sys.exit('LiveProbe is not running in Live (no %s)' % os.path.join(PROBE_DIR, 'ready.json'))

    def __call__(self, cmd, **args):
        _n[0] += 1
        cid = '%d-%04d' % (int(time.time() * 1000), _n[0])
        tmp = os.path.join(PROBE_DIR, 'cmd-%s.json.tmp' % cid)
        with open(tmp, 'w') as f:
            json.dump({'id': cid, 'cmd': cmd, 'args': args}, f)
        os.replace(tmp, os.path.join(PROBE_DIR, 'cmd-%s.json' % cid))
        res = os.path.join(PROBE_DIR, 'res-%s.json' % cid)
        end = time.time() + 5
        while time.time() < end:
            if os.path.exists(res):
                try:
                    with open(res) as f:
                        data = json.load(f)
                except (OSError, ValueError):
                    time.sleep(0.02)
                    continue
                os.remove(res)
                if not data['ok']:
                    raise RuntimeError('%s: %s' % (cmd, data['error']))
                return data
            time.sleep(0.02)
        raise RuntimeError('%s: no answer from LiveProbe in 5 s' % cmd)

    def r(self, cmd, **args):
        return self(cmd, **args)['result']

    def msg(self):
        return self('state')['firstloop']['message']


class Case:
    def __init__(self, name):
        self.name, self.fails, self.notes = name, [], []

    def check(self, ok, what):
        (self.notes if ok else self.fails).append(what)
        return ok


def track_of(state, name):
    for t in state['tracks']:
        if t['name'] == name:
            return t
    return None


def clip_on(state, name):
    t = track_of(state, name)
    return t['clips'][0] if t and t['clips'] else None


def check_fitted(p, track, case, plays_on=True):
    time.sleep(1.5)
    st = p.r('state')
    clip = clip_on(st, track)
    if not case.check(clip is not None, 'a clip on "%s"' % track):
        return st, None
    tempo = st['tempo']
    case.check(80 <= tempo <= 160, 'tempo %.2f is in 80-160' % tempo)
    case.check(clip['looping'], 'clip loops (looping=%s)' % clip['looping'])
    case.check(not clip['is_recording'], 'clip finished recording')
    if clip.get('is_audio_clip'):
        case.check(clip['warping'], 'clip is warped (warping=%s)' % clip['warping'])
        marks = clip.get('warp_markers')
        case.notes.append('warp markers %s' % marks)
        end = clip['loop_end']
        # the last one is Live's shadow marker, at the recording tempo
        inside = [(b, s) for b, s in marks[:-1] if 0 < b <= end + 1e-3] if isinstance(marks, list) else []
        if case.check(inside, 'a warp marker inside the loop'):
            spb = 60.0 / tempo
            for b, s in inside:
                case.check(abs(s / b - spb) / spb < 0.02,
                           'marker %.3f beats @ %.3f s plays at its own speed (%.3f s/beat, want %.3f)'
                           % (b, s, s / b, spb))
    if plays_on:
        wait = clip['loop_end'] * 60.0 / tempo + 1.0
        time.sleep(wait)
        clip2 = clip_on(p.r('state'), track)
        case.check(clip2 and clip2['is_playing'], 'still playing after one pass (%.1f s later)' % wait)
    return st, clip


# --------------------------------------------------------------- the cases --
def first_loop(p, track, case, rec_tempo):
    p.r('tempo', bpm=rec_tempo)
    p.r('select', track=track)
    case.notes.append(p.r('press', pad='A16'))
    time.sleep(LOOP_SECS)
    case.notes.append(p.r('press', pad='A16'))
    return check_fitted(p, track, case)


def case_slower(p, track):
    case = Case('first loop recorded at 150, fitted slower (~120)')
    first_loop(p, track, case, 150.0)
    return case


def case_faster(p, track):
    case = Case('first loop recorded at 100, fitted faster (~120)')
    first_loop(p, track, case, 100.0)
    return case


def case_cancel(p, track):
    case = Case('a quick second press cancels')
    p.r('select', track=track)
    p.r('press', pad='A16')
    time.sleep(0.4)
    m = p.r('press', pad='A16')
    case.check('cancelled' in m, 'says cancelled (%r)' % m)
    time.sleep(1.0)
    case.check(clip_on(p.r('state'), track) is None, 'no clip left')
    return case


def case_redo(p, track):
    case = Case('redo while recording starts over')
    p.r('select', track=track)
    p.r('press', pad='A16')
    time.sleep(3)
    m = p.r('press', pad='A15')
    case.check('recording the first loop' in m, 'records again (%r)' % m)
    time.sleep(LOOP_SECS)
    p.r('press', pad='A16')
    check_fitted(p, track, case, plays_on=False)
    time.sleep(1.0)
    clips = track_of(p.r('state'), track)['clips']
    case.check(len(clips) == 1, 'one clip on the track, the thrown away take deleted (%d)' % len(clips))
    return case


def case_delete_noticed(p, track):
    case = Case('deleting the recording clip is noticed, the next press records again')
    p.r('select', track=track)
    p.r('press', pad='A16')
    time.sleep(3)
    p.r('delete_clip', track=track)
    time.sleep(1.5)
    st = p('state')
    case.check(st['firstloop']['take'] is None, 'FirstLoop forgot the take')
    case.check('was deleted' in st['firstloop']['message'], 'says so (%r)' % st['firstloop']['message'])
    m = p.r('press', pad='A16')
    case.check('recording the first loop' in m, 'the next press records (%r)' % m)
    time.sleep(LOOP_SECS)
    p.r('press', pad='A16')
    check_fitted(p, track, case)
    return case


def case_delete_quick(p, track):
    case = Case('deleting the recording clip and pressing at once records again')
    p.r('select', track=track)
    p.r('press', pad='A16')
    time.sleep(3)
    p.r('delete_clip', track=track)
    m = p.r('press', pad='A16')
    case.check('recording the first loop' in m, 'the press records (%r)' % m)
    time.sleep(LOOP_SECS)
    p.r('press', pad='A16')
    check_fitted(p, track, case)
    return case


def wait_for(p, what, test, secs=20.0):
    end = time.time() + secs
    while time.time() < end:
        st = p.r('state')
        if test(st):
            return st
        time.sleep(0.2)
    raise RuntimeError('waited %.0f s for %s' % (secs, what))


def recording(st, name):
    clip = clip_on(st, name)
    return bool(clip and clip['is_recording'])


def triggered(st, name):
    # Live blinks a slot (or the clip in it) that waits for a launch quantization line
    t = track_of(st, name)
    if t is None:
        return False
    return bool(t['triggered_slots']) or any(c.get('is_triggered') for c in t['clips'])


def audio_start(p, name):
    """Song time where the recording clip's audio starts (Live starts a
    little after FirstLoop fires it): the median of a few readings."""
    seen = []
    for _ in range(5):
        st = p.r('state')
        clip = clip_on(st, name)
        if clip and clip['is_recording']:
            seen.append(st['song_time'] - clip['playing_position'])
        time.sleep(0.1)
    if not seen:
        raise RuntimeError('"%s" is not recording' % name)
    return sorted(seen)[len(seen) // 2]


def press_at(p, pad, beat):
    """Press a pad once the song reaches a beat (to within about 0.1 beat)."""
    while p.r('state')['song_time'] < beat:
        time.sleep(0.02)
    return p.r('press', pad=pad)


def check_in_step(p, case, name, start, length, what='in step with what it was recorded over'):
    # the audio recorded at song time t plays again at t, a whole number of loops later
    st = p.r('state')
    clip = clip_on(st, name)
    # the loop's start (its start marker) is where it started
    want = clip['loop_start'] + (clip['start_marker'] - clip['loop_start'] + st['song_time'] - start) % length
    off = (clip['playing_position'] - want + length / 2) % length - length / 2
    return case.check(abs(off) < 0.05, '%s (off by %.3f beats)' % (what, off))


def case_layer(p, track):
    case = Case('loop now: a layer records at the press on its own track; a late close trims to the bar')
    first_loop(p, track, Case('(first loop for the layer)'), 120.0)
    p.r('select', track=track)
    m = p.r('press', pad='A14')
    case.check('recording on' in m, 'records a layer (%r)' % m)
    layer = p.r('state')['selected_track']
    case.check(layer != track, 'on a new track (%r)' % layer)
    wait_for(p, 'the layer to start recording at once', lambda st: recording(st, layer), secs=1.0)
    start = p('state')['firstloop']['take']['start_beat']
    audio = audio_start(p, layer)
    case.notes.append('Live started recording %.3f beats after FirstLoop fired it' % (audio - start))
    m = press_at(p, 'A14', start + 8.5)     # half a beat after bar 2 ended
    case.check('in 0.0 s' in m or 'closing' not in m, 'ends at once, on bar 2 (%r)' % m)
    wait_for(p, 'the layer to finish', lambda st: not recording(st, layer), secs=3.0)
    time.sleep(1.0)
    clip = clip_on(p.r('state'), layer)
    if not case.check(clip is not None, 'a clip on the layer'):
        return case
    case.check(clip['looping'], 'the layer loops')
    length = clip['loop_end'] - clip['loop_start']
    case.check(abs(length - 8.0) < 1e-3, 'the layer is 2 bars (%.3f beats)' % length)
    check_in_step(p, case, layer, audio, length)
    time.sleep(5.0)
    check_in_step(p, case, layer, audio, length, 'still in step after it wrapped')
    return case


def case_top(p, track):
    case = Case('loop: a layer waits for the top, ends after whole loops, and plays in step')
    first_loop(p, track, Case('(first loop for the layer)'), 120.0)
    time.sleep(2.0)                         # a quarter into the 8 s loop
    p.r('select', track=track)
    m = p.r('press', pad='A16')
    case.check('records from the top' in m, 'waits for the top (%r)' % m)
    layer = p.r('state')['selected_track']
    time.sleep(0.5)
    case.check(not recording(p.r('state'), layer), 'not recording before the top')
    wait_for(p, 'Live to blink the slot', lambda st: triggered(st, layer) and not recording(st, layer), secs=9.0)
    case.check(True, 'Live blinks the slot while it waits')
    wait_for(p, 'the layer to start on the top', lambda st: recording(st, layer), secs=9.0)
    take = p('state')['firstloop']['take']
    top = take['top']
    case.check(take['live_starts'] and abs(take['start_beat'] - top) < 1e-6, 'Live started it on its line')
    audio = audio_start(p, layer)
    case.check(abs(audio - top) < 0.02, 'recording starts on the top (%.4f beats off)' % (audio - top))
    case.check(not triggered(p.r('state'), layer), 'no launch left blinking')
    while p.r('state')['song_time'] < top + 1.0:
        time.sleep(0.05)
    case.check(recording(p.r('state'), layer), 'still recording past the top')
    m = press_at(p, 'A16', top + 20.0)      # a quarter into the second time round
    case.check('at the end of the loop' in m, 'records on to the end of the loop (%r)' % m)
    st = wait_for(p, 'Live to blink the closing clip', lambda st: triggered(st, layer) or not recording(st, layer), secs=12.0)
    case.check(triggered(st, layer), 'Live blinks the clip while it closes')
    t = p('state')['firstloop']['take']
    case.check(t is not None and t['live_stops'] and abs(t['blink_stop'] - (top + 32.0)) < 1e-6,
               'Live ends it on the end of the loop (%r)' % (t and t['blink_stop']))
    wait_for(p, 'the layer to finish', lambda st: not recording(st, layer), secs=12.0)
    seen = p.r('state')['song_time'] - top
    case.check(seen < 33.0, 'it ended on the line, not later (seen at %.2f)' % seen)
    time.sleep(0.15)
    check_in_step(p, case, layer, top, 32.0, 'in step at once, as it ends (no jump)')
    time.sleep(1.0)
    clip = clip_on(p.r('state'), layer)
    if not case.check(clip is not None, 'a clip on the layer'):
        return case
    length = clip['loop_end'] - clip['loop_start']
    case.check(abs(length - 32.0) < 1e-3, 'the layer is twice the first loop (%.3f beats)' % length)
    case.check(clip['looping'] and clip['is_playing'], 'the layer loops (%r)' % {
        k: clip[k] for k in ('looping', 'is_playing', 'loop_start', 'loop_end', 'start_marker')})
    # it starts on the top: recording started a little before it
    check_in_step(p, case, layer, top, length)
    time.sleep(9.0)
    check_in_step(p, case, layer, top, length, 'still in step a loop later')
    return case


def case_wait_cancel(p, track):
    case = Case('loop: pressing again while it waits for the top cancels it')
    first_loop(p, track, Case('(first loop for the layer)'), 120.0)
    time.sleep(2.0)
    p.r('select', track=track)
    p.r('press', pad='A16')
    layer = p.r('state')['selected_track']
    time.sleep(1.0)
    m = p.r('press', pad='A16')
    case.check('had not started yet' in m, 'cancels (%r)' % m)
    time.sleep(7.0)                         # past the top
    st = p('state')
    case.check(not recording(st['result'], layer), 'nothing records later')
    case.check(st['firstloop']['take'] is None, 'FirstLoop has no take')
    case.check(st['result']['clip_trigger_quantization'] != 'q_no_q', 'launch quantization is back')
    return case


def case_knobs(p, track):
    case = Case('knobs: tempo and volume')
    first_loop(p, track, Case('(first loop for the knobs)'), 120.0)
    t0 = p.r('state')['tempo']
    p.r('turn', knob='A1', value=64)        # the first value only sets where the knob is
    m = p.r('turn', knob='A1', value=70)
    t1 = p.r('state')['tempo']
    case.check(abs(t1 - t0 - 3.0) < 0.01, 'tempo +3.00 for 6 steps (%.2f -> %.2f, %r)' % (t0, t1, m))
    p.r('turn', knob='A1', value=64)
    case.check(abs(p.r('state')['tempo'] - t0) < 0.01, 'and back')
    p.r('turn', knob='A2', value=64)
    m = p.r('turn', knob='A2', value=54)
    case.check('volume' in m, 'volume knob answers (%r)' % m)
    p.r('turn', knob='A2', value=64)
    return case


def case_now_blink(p, track):
    case = Case("loop now: blinks while it closes, FirstLoop ends it on the bar, Live's line changes nothing")
    first_loop(p, track, Case('(first loop for the layer)'), 120.0)
    p.r('select', track=track)
    p.r('press', pad='A14')
    layer = p.r('state')['selected_track']
    wait_for(p, 'the layer to start recording at once', lambda st: recording(st, layer), secs=1.0)
    start = p('state')['firstloop']['take']['start_beat']
    m = press_at(p, 'A14', start + 5.0)     # a beat into bar 2: ends on bar 2's end
    case.check('at the end of the bar' in m, 'closes at the end of the bar (%r)' % m)
    st = wait_for(p, 'Live to blink the closing clip', lambda st: triggered(st, layer) or not recording(st, layer), secs=3.0)
    case.check(triggered(st, layer), 'Live blinks the clip while it closes')
    t = p('state')['firstloop']['take']
    line = t and t['blink_stop']
    case.check(t is not None and not t['live_stops'] and line and line > t['stop_at'],
               "Live's line is after the end (%r, end %r)" % (line, t and t['stop_at']))
    wait_for(p, 'the layer to finish', lambda st: not recording(st, layer), secs=4.0)
    seen = p.r('state')['song_time'] - start
    case.check(seen < 9.0, 'FirstLoop ended it on the bar (seen at %.2f)' % seen)
    case.check(not triggered(p.r('state'), layer), 'the fire replaced the blinking stop')
    time.sleep(1.0)
    clip = clip_on(p.r('state'), layer)
    length = clip['loop_end'] - clip['loop_start']
    case.check(abs(length - 8.0) < 1e-3, 'the layer is 2 bars (%.3f beats)' % length)
    if line:
        while p.r('state')['song_time'] < line + 1.0:   # past Live's line: nothing happens there
            time.sleep(0.2)
        clip = clip_on(p.r('state'), layer)
        case.check(clip['is_playing'] and not clip['is_recording'], "still looping after Live's line")
        st = p('state')['firstloop']['take']
        case.check(st is None, 'FirstLoop is done with it')
    return case


def as_recorded(p, case, name, anchor, length, what):
    # plays where it was recorded: its loop start on the anchor, whole loops on
    st = p.r('state')
    clip = clip_on(st, name)
    if not case.check(clip is not None and clip['is_playing'], '%s: playing' % what):
        return False
    want = clip['loop_start'] + (st['song_time'] - anchor) % length
    off = (clip['playing_position'] - want + length / 2) % length - length / 2
    return case.check(abs(off) < 0.05, '%s (off by %.3f beats, start marker %.3f)' % (what, off, clip['start_marker']))


def relaunch(p, case, name, anchor, length, into, what):
    """Stop a loop, then launch it again (1-bar quantization) once it would
    be `into` beats into its loop, so Live's bar line falls there and not on
    its start; check it plays where it was recorded."""
    slot = clip_on(p.r('state'), name)['slot']
    p.r('fire', track=name, slot=-1)
    wait_for(p, '"%s" to stop' % name, lambda st: not clip_on(st, name)['is_playing'], secs=4.0)
    while True:
        t = p.r('state')['song_time']
        at = (t - anchor) % length
        if into - 3.5 < at < into - 0.5:
            break
        time.sleep(0.05)
    line = math.floor(t / 4.0 + 1e-9) * 4.0 + 4.0
    p.r('fire', track=name, slot=slot)
    wait_for(p, '"%s" to start' % name, lambda st: clip_on(st, name)['is_playing'], secs=4.0)
    time.sleep(0.3)
    case.notes.append('launched on beat %.1f, %.1f beats into its loop' % (line, (line - anchor) % length))
    return as_recorded(p, case, name, anchor, length, what)


def case_relaunch(p, track):
    case = Case('relaunch: a loop stopped and launched again plays in step, not from its start')
    first_loop(p, track, Case('(first loop)'), 120.0)
    time.sleep(2.0)
    p.r('select', track=track)
    p.r('press', pad='A16')
    layer = p.r('state')['selected_track']
    wait_for(p, 'the layer to start on the top', lambda st: recording(st, layer), secs=9.0)
    top = p('state')['firstloop']['take']['top']
    press_at(p, 'A16', top + 20.0)          # two loops long
    end = time.time() + 20.0
    while p('state')['firstloop']['take'] is not None:
        if time.time() > end:
            raise RuntimeError('waited 20 s for the layer to be done')
        time.sleep(0.2)
    time.sleep(0.5)
    as_recorded(p, case, layer, top, 32.0, 'the layer is in step as recorded')
    p.r('quantization', name='q_bar')
    relaunch(p, case, layer, top, 32.0, 16.0, 'the 2-loop layer, launched on its second half, plays it')
    relaunch(p, case, layer, top, 32.0, 8.0, 'launched again on bar 3 of its first half, plays from there')
    relaunch(p, case, track, top, 16.0, 8.0, 'the first loop, launched on its bar 3, plays from there')
    time.sleep(1.0)
    as_recorded(p, case, layer, top, 32.0, 'the layer is still in step')
    # unquantized: Live starts it at once from its start marker; FirstLoop moves it into step
    p.r('fire', track=layer, slot=-1)
    wait_for(p, 'the layer to stop', lambda st: not clip_on(st, layer)['is_playing'], secs=4.0)
    time.sleep(1.3)
    p.r('quantization', name='q_no_q')
    try:
        p.r('fire', track=layer, slot=clip_on(p.r('state'), layer)['slot'])
        time.sleep(0.4)
        as_recorded(p, case, layer, top, 32.0, 'an unquantized launch is moved into step')
    finally:
        p.r('quantization', name='q_bar')
    return case


MIDI_TRACK = ['S61 - Keys']


def midi_rig(p):
    # MIDI tracks of the test's own: they can be armed whatever is plugged in
    p.r('midi_rig')
    time.sleep(0.5)
    p.r('midi_wire')
    return 'Rig take'


def case_top_midi(p, track):
    case = Case('loop on MIDI: starts on the beat before the top, Live ends it on the loop, in step at once')
    first_loop(p, track, Case('(first loop on audio)'), 120.0)
    midi = midi_rig(p)
    time.sleep(1.5)
    p.r('select', track=midi)
    m = p.r('press', pad='A16')
    case.check('records from the top' in m, 'waits for the top (%r)' % m)
    wait_for(p, 'Live to blink the slot', lambda st: triggered(st, midi) and not recording(st, midi), secs=9.0)
    wait_for(p, 'the take to start', lambda st: recording(st, midi), secs=9.0)
    take = p('state')['firstloop']['take']
    top = take['top']
    begin = audio_start(p, midi)
    case.check(abs(top - 1 - begin) < 0.005, 'Live started recording %.3f beats before the top' % (top - begin))
    case.check(not triggered(p.r('state'), midi), 'the early fire replaced the blinking launch')
    while p.r('state')['song_time'] < top + 1.0:
        time.sleep(0.05)
    case.check(recording(p.r('state'), midi), "still recording past Live's line at the top")
    m = press_at(p, 'A16', top + 4.0)
    t = p('state')['firstloop']['take']
    case.check(t['live_stops'] or t['blink_stop'] is None, 'Live is to end it (%r)' % t)
    wait_for(p, 'the take to finish', lambda st: not recording(st, midi), secs=12.0)
    st = p.r('state')
    case.check(st['song_time'] < top + 17.0, 'it ended on the end of the loop (seen at %.2f)' % (st['song_time'] - top))
    clip = clip_on(st, midi)
    case.notes.append('as it ended: loop %.4f-%.4f (the take, %.4f beats from where it began)'
                      % (clip['loop_start'], clip['loop_end'], top + 16 - begin))
    time.sleep(0.3)
    clip = clip_on(p.r('state'), midi)
    case.check([round(clip[k], 6) for k in ('loop_start', 'loop_end', 'start_marker')] == [1.0, 17.0, 1.0],
               'loop 1-17 from its start (%r)' % {
                   k: clip[k] for k in ('loop_start', 'loop_end', 'start_marker')})
    check_in_step(p, case, midi, top, 16.0, 'in step at once, as it ends (no jump)')
    time.sleep(8.5)
    check_in_step(p, case, midi, top, 16.0, 'still in step a loop later')
    return case


def heard_close(p, track, case, late):
    """Play a take into a MIDI track and check what Live plays as it closes:
    the loop at once and in step, and nothing else (no hits from before the
    top, which came back at the end of the loop)."""
    first_loop(p, track, Case('(first loop on audio)'), 120.0)
    p.r('select', track=midi_rig(p))
    st = p.r('state')
    first = clip_on(st, track)
    top = round(st['song_time'] + 16 - first['playing_position'])
    if top - st['song_time'] < 8:
        top += 16
        while p.r('time') < top - 15:
            time.sleep(0.1)
    begin = math.floor(p.r('time') / 4 + 1) * 4         # the bar line the rig's clips start on
    if begin - p.r('time') < 0.5:
        time.sleep(0.5)
        begin += 4
    # tapped along before the top, then a take: some hits a little early on
    # the top, one held, the last a little early on the next top
    played = [(40, -1.5, .1), (41, -.55, .1), (42, -.3, .1), (36, -.05, .1), (38, -.1, 3), (43, 1, .1),
              (44, 6, 2.5), (45, 12, .1), (46, 15.6, .1), (36, 15.97, .02)]
    want = [(36, 0), (38, 0), (43, 1), (44, 6), (45, 12), (46, 15.6)]
    p.r('midi_clip', track='Rig play', slot=0, length=top - begin + 40,
        notes=[[q, top - begin + t, d, 100] for q, t, d in played])
    p.r('quantization', name='q_bar')
    p.r('fire', track='Rig play', slot=0)
    p.r('fire', track='Rig heard', slot=0)
    m = p.r('press', pad='A16')
    case.check('records from the top' in m, 'waits for the top (%r)' % m)
    m = press_at(p, 'A16', top + (16.1 if late else 8.0))
    case.check('closing' in m, 'closes (%r)' % m)
    end = p('state')['firstloop']['take']['stop_at'] - top - 16
    while p.r('time') < top + 40:
        time.sleep(0.1)
    now = p.r('notes', track='Rig heard', slot=0)
    off = now['song_time'] - now['position'] - top - 16
    heard = [(n[1], n[0] + off) for n in now['notes'] if n[0] + off > -0.01]
    due = [(q, t + k) for k in (0, 16) for q, t in want if end <= t + k < 22]
    missed = [d for d in due if not any(d[0] == q and abs(d[1] - t) < 0.02 for q, t in heard)]
    extra = [(q, round(t, 3)) for q, t in heard if t < 22 and
             not any(d[0] == q and abs(d[1] - t) < 0.02 for d in due)]
    # a note held when a late close ends goes on from there
    extra = [(q, t) for q, t in extra if not (late and q == 38 and abs(t - end) < 0.02)]
    case.notes.append('it ended %.2f beats after the end of the loop' % end)
    case.check(not missed, 'every hit of the loop is heard from there on (missed %r)' % missed)
    case.check(not extra, 'and nothing else (extra %r)' % extra)
    clip = clip_on(p.r('state'), 'Rig take')
    case.check([round(clip[k], 4) for k in ('loop_start', 'loop_end', 'start_marker')] == [1.0, 17.0, 1.0],
               "the loop and its start marker are on the clip's grid (%r)"
               % [clip[k] for k in ('loop_start', 'loop_end', 'start_marker')])
    return case


def case_heard(p, track):
    return heard_close(p, track, Case('MIDI loop closed in time: Live plays just the loop, from its first hit'), False)


def case_heard_late(p, track):
    return heard_close(p, track, Case('MIDI loop closed late: Live plays just the loop, in step'), True)


def case_heard_now(p, track):
    # a steady pattern of 1/16s, a bar long, played until just after the
    # close: the loop goes on with it, every hit in its place
    case = Case('MIDI loop now: Live plays on in step as it closes, no hit missing or extra')
    first_loop(p, track, Case('(first loop on audio)'), 120.0)
    p.r('select', track=midi_rig(p))
    begin = math.floor(p.r('time') / 4 + 1) * 4
    if begin - p.r('time') < 1.5:
        begin += 4
        while p.r('time') < begin - 3:
            time.sleep(0.05)
    notes = [[60 + i % 16, i * 0.25 + 0.05, 0.1, 100] for i in range(16 * 4)]
    p.r('midi_clip', track='Rig play', slot=0, length=17, notes=[n for n in notes if n[1] < 15.3])
    p.r('quantization', name='q_bar')
    p.r('fire', track='Rig play', slot=0)
    p.r('fire', track='Rig heard', slot=0)
    press_at(p, 'A14', begin + 5.3)
    start = p('state')['firstloop']['take']['start_beat']
    m = press_at(p, 'A14', start + 6.0)
    case.check('at the end of the bar' in m, 'closes at the end of the bar (%r)' % m)
    end = p('state')['firstloop']['take']['stop_at']
    while p.r('time') < end + 20:
        time.sleep(0.1)
    now = p.r('notes', track='Rig heard', slot=0)
    off = now['song_time'] - now['position'] - begin
    heard = [(n[1], n[0] + off) for n in now['notes'] if n[0] + off >= end - begin]
    due = [(60 + i % 16, i * 0.25 + 0.05) for i in range(16 * 20) if end - begin <= i * 0.25 + 0.05 < end - begin + 17]
    missed = [d for d in due if not any(d[0] == q and abs(d[1] - t) < 0.02 for q, t in heard)]
    extra = [(q, round(t, 3)) for q, t in heard if t < end - begin + 17 and
             not any(d[0] == q and abs(d[1] - t) < 0.02 for d in due)]
    case.check(not missed, 'every hit of the loop is heard from there on (missed %r)' % missed)
    case.check(not extra, 'and nothing else (extra %r)' % extra)
    return case


def case_seam(p, track):
    case = Case("seam: Live's MIDI notes at a loop's ends join up")
    kick, hat, snare = 36, 42, 38
    got = p.r('seam', track=MIDI_TRACK[0], start=0.0, length=16.0, window=0.16,
              notes=[[kick, 0.02, 0.1, 90], [hat, 0.03, 0.1, 80], [snare, 8.0, 0.1, 100],
                     [kick, 15.95, 0.1, 110], [hat, 16.08, 0.1, 70]])
    notes = [(n[0], n[1], n[3]) for n in got['notes']]
    case.check(got['joined'] == 3, '3 notes changed (%r)' % got['joined'])
    case.check(sorted(notes) == [(kick, 0.02, 110), (snare, 8.0, 100), (hat, 0.03, 80)],
               'one kick and one hat, where they were hit, the kick as loud as the louder (%r)' % notes)
    return case


def undo_fits(p, case, first, layer, tempo, bars, per_beat, what):
    """After a tempo undo: the tempo, both loops' lengths, the first loop on
    a bar line and the layer in step with it, now and a loop later."""
    beats = bars * 4.0
    for when in ('', ', a loop later'):
        st = p.r('state')
        a, b = clip_on(st, first), clip_on(st, layer)
        if not when:
            case.check(abs(st['tempo'] - tempo) < 0.05, '%s: tempo %.2f, want %.2f' % (what, st['tempo'], tempo))
            for c, name in ((a, 'first loop'), (b, 'layer')):
                length = c['loop_end'] - c['loop_start']
                case.check(abs(length - beats) < 1e-3, '%s: the %s is %.3f beats, want %g' % (what, name, length, beats))
            spb = 60.0 / tempo * per_beat
            for beat, secs in a['warp_markers'][:-1]:
                case.check(beat == 0 or abs(secs / beat / spb - 1) < 0.02,
                           '%s: marker %.3f beats @ %.3f s' % (what, beat, secs))
        case.check(a['is_playing'] and b['is_playing'], '%s: both play%s' % (what, when))
        into = a['playing_position'] - a['loop_start']
        off = (st['song_time'] - into + 2) % 4 - 2
        case.check(abs(off) < 0.02, '%s: the first loop starts on a bar line (off by %.4f)%s' % (what, off, when))
        off = (b['playing_position'] - b['loop_start'] - into + beats / 2) % beats - beats / 2
        case.check(abs(off) < 0.02, '%s: the layer is in step with it (off by %.4f)%s' % (what, off, when))
        if not when:
            time.sleep(beats * 60.0 / tempo + 0.7)


def undo_press(p, case, what):
    # press it and watch how long the loops take to be where they should
    case.notes.append(p.r('press', pad='B10'))
    seen = []
    for _ in range(8):
        st = p.r('state')
        seen.append(' '.join('%.3f' % (c['playing_position'] - c['loop_start'] - st['song_time'])
                             for t in st['tracks'] for c in t['clips'] if c['is_playing']))
        time.sleep(0.08)
    case.notes.append('%s: clip - song position every 0.1 s or so: %s' % (what, ' | '.join(seen)))
    case.check(len(set(seen[-2:])) == 1, '%s: the loops are in place within about 0.7 s' % what)
    time.sleep(1.0)


def case_undo(p, track, arrange=False):
    case = Case('tempo undo: 4 bars at 120 become 6 at 180, with a MIDI layer, and back'
                + (', with Arrangement Record on' if arrange else ''))
    if arrange:
        p.r('arrange', on=True)
        time.sleep(1.0)
    first_loop(p, track, Case('(first loop on audio)'), 180.0)
    played = p.r('state')['tempo']          # the tempo of 4 bars, about 120
    midi = midi_rig(p)
    time.sleep(1.5)
    p.r('midi_clip', track='Rig play', slot=0, length=4.0, looping=True, notes=[[60, 1.0, 0.5, 100]])
    p.r('fire', track='Rig play', slot=0)
    p.r('select', track=midi)
    p.r('press', pad='A16')
    wait_for(p, 'the layer to start', lambda st: recording(st, midi), secs=20.0)
    top = p('state')['firstloop']['take']['top']
    press_at(p, 'A16', top + 4.0)
    wait_for(p, 'the layer to finish', lambda st: not recording(st, midi), secs=12.0)
    p.r('fire', track='Rig play', slot=-1)
    time.sleep(1.5)
    slot = clip_on(p.r('state'), midi)['slot']
    before = p.r('notes', track=midi, slot=slot)['notes']
    case.check(len(before) >= 2, 'the layer has notes (%d)' % len(before))
    ratio = 60.0 * 24 / 180.0 / (60.0 * 16 / played)    # whole bars: a little off the length played
    undo_press(p, case, 'undo')
    after = p.r('notes', track=midi, slot=slot)['notes']
    case.check(len(after) == len(before) and
               all(abs(x[0] * 1.5 - y[0]) < 2e-3 and abs(x[2] * 1.5 - y[2]) < 2e-3 for x, y in zip(before, after)),
               'its notes are at 1.5 times their beat (%r -> %r)' % (before[:2], after[:2]))
    undo_fits(p, case, track, midi, 180.0, 6, 1.0 / ratio, 'undone')
    undo_press(p, case, 'back')
    undo_fits(p, case, track, midi, played, 4, 1.0, 'back')
    after = p.r('notes', track=midi, slot=slot)['notes']
    case.check(len(after) == len(before) and all(abs(x[0] - y[0]) < 2e-3 for x, y in zip(before, after)),
               'its notes are back')
    if not arrange:
        st = p.r('state')
        clip = clip_on(st, midi)
        anchor = st['song_time'] - (clip['playing_position'] - clip['loop_start'])
        p.r('quantization', name='q_bar')
        relaunch(p, case, midi, anchor, 16.0, 8.0, 'the layer, stopped and launched on its bar 3, plays from there')
    return case


def case_undo_arranging(p, track):
    return case_undo(p, track, arrange=True)


CASES = {'slower': case_slower, 'faster': case_faster, 'cancel': case_cancel, 'redo': case_redo,
         'delete': case_delete_noticed, 'delete_quick': case_delete_quick, 'layer': case_layer, 'top': case_top, 'wait_cancel': case_wait_cancel,
         'knobs': case_knobs, 'now_blink': case_now_blink, 'seam': case_seam, 'top_midi': case_top_midi,
         'heard': case_heard, 'heard_late': case_heard_late, 'heard_now': case_heard_now,
         'relaunch': case_relaunch, 'undo': case_undo, 'undo_arranging': case_undo_arranging}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cases', nargs='*', help='any of: ' + ', '.join(CASES))
    ap.add_argument('--track', default='FP-90X')
    ap.add_argument('--midi-track', default=MIDI_TRACK[0], help='a MIDI track for the seam case')
    ap.add_argument('--test-set', action='store_true', help='Live has a test set open: clips may be deleted')
    ap.add_argument('--state', action='store_true', help="print what Live has and stop")
    a = ap.parse_args()
    MIDI_TRACK[0] = a.midi_track
    p = Probe()
    if a.state:
        print(json.dumps(p('state'), indent=1))
        return
    if not a.test_set:
        sys.exit('the cases delete clips and tracks: open a test set in Live and add --test-set')
    st = p.r('state')
    tracks = [t['name'] for t in st['tracks']]
    # a group track ("FP-90x's") can't record: its arm is None
    track = next((t['name'] for t in st['tracks']
                  if a.track.lower() in t['name'].lower() and t['arm'] is not None), None)
    if track is None:
        sys.exit('no track like %r in %s' % (a.track, tracks))
    names = a.cases or list(CASES)
    results = []
    for name in names:
        p.r('clear', keep=tracks)
        p.r('select', track=track)
        time.sleep(1.0)
        print('-- %s' % name, flush=True)
        try:
            case = CASES[name](p, track)
        except Exception as e:
            case = Case(name)
            case.fails.append('error: %s' % e)
        results.append(case)
        print('   %s: %s' % ('PASS' if not case.fails else 'FAIL', case.name))
        for f in case.fails:
            print('   x %s' % f)
        for n in case.notes:
            print('     %s' % n)
    p.r('clear', keep=tracks)
    p.r('tempo', bpm=120.0)
    bad = [c for c in results if c.fails]
    print('\n%d of %d cases passed' % (len(results) - len(bad), len(results)))
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
