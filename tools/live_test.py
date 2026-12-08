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


def case_layer(p, track):
    case = Case('a layer on a playing loop gets its own track')
    first_loop(p, track, Case('(first loop for the layer)'), 120.0)
    p.r('select', track=track)
    m = p.r('press', pad='A16')
    case.check('recording on' in m, 'records a layer (%r)' % m)
    layer = p.r('state')['selected_track']
    case.check(layer != track, 'on a new track (%r)' % layer)
    # Live starts recording on the launch quantization line
    wait_for(p, 'the layer to start recording', lambda st: recording(st, layer))
    time.sleep(4.5)
    m = p.r('press', pad='A16')
    case.check('loop on' in m, 'closes (%r)' % m)
    st = wait_for(p, 'the layer to stop recording', lambda st: not recording(st, layer))
    clip = clip_on(st, layer)
    case.check(clip and clip['looping'], 'the layer loops (%s)' % clip)
    return case


def case_early_close(p, track):
    case = Case('closing a layer before Live starts recording it cancels it')
    first_loop(p, track, Case('(first loop for the layer)'), 120.0)
    if p.r('state')['clip_trigger_quantization'] in ('q_no_q', 'None'):
        case.notes.append('launch quantization is None: Live records at once, nothing to try')
        return case
    p.r('select', track=track)
    m = p.r('press', pad='A16')
    layer = p.r('state')['selected_track']
    time.sleep(1.2)
    st = p.r('state')
    if recording(st, layer):
        case.notes.append('Live had already started recording; try again')
        return case
    m = p.r('press', pad='A16')
    case.check('had not started recording' in m, 'cancels (%r)' % m)
    time.sleep(10.0)                        # past the next 4-bar line
    st = p('state')
    case.check(not recording(st['result'], layer), 'nothing records later')
    case.check(st['firstloop']['take'] is None, 'FirstLoop has no take')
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


CASES = {'slower': case_slower, 'faster': case_faster, 'cancel': case_cancel, 'redo': case_redo,
         'delete': case_delete_noticed, 'delete_quick': case_delete_quick, 'layer': case_layer, 'early_close': case_early_close,
         'knobs': case_knobs}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cases', nargs='*', help='any of: ' + ', '.join(CASES))
    ap.add_argument('--track', default='FP-90X')
    ap.add_argument('--test-set', action='store_true', help='Live has a test set open: clips may be deleted')
    ap.add_argument('--state', action='store_true', help="print what Live has and stop")
    a = ap.parse_args()
    p = Probe()
    if a.state:
        print(json.dumps(p('state'), indent=1))
        return
    if not a.test_set:
        sys.exit('the cases delete clips and tracks: open a test set in Live and add --test-set')
    st = p.r('state')
    tracks = [t['name'] for t in st['tracks']]
    track = next((t for t in tracks if a.track.lower() in t.lower()), None)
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
