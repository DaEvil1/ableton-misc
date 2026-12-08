# LiveProbe - a test helper for FirstLoop, run inside Live as a control
# surface (Input and Output: None). It takes commands from files that
# tools/live_test.py writes, presses FirstLoop's pads and turns its knobs
# (the same listeners the MPD218's MIDI reaches), does what you would do
# by hand (delete a clip or a track, stop), and reports what Live has.
#
# It deletes clips and tracks when told to: use it on a test set only.

import gc
import json
import os
import tempfile
import time
import traceback

import Live
from _Framework.ControlSurface import ControlSurface
from _Framework.InputControlElement import MIDI_NOTE_TYPE, MIDI_CC_TYPE

PROBE_DIR = os.path.join(tempfile.gettempdir(), 'FirstLoopProbe')


def create_instance(c_instance):
    return LiveProbe(c_instance)


class LiveProbe(ControlSurface):

    def __init__(self, c_instance):
        ControlSurface.__init__(self, c_instance)
        self._running = True
        try:
            os.makedirs(PROBE_DIR, exist_ok=True)
            for name in os.listdir(PROBE_DIR):    # nothing left over from last time
                os.remove(os.path.join(PROBE_DIR, name))
        except OSError:
            self.log_message(traceback.format_exc())
        self._timer = None
        timer = self._schedule()
        self._write('ready.json', {'time': time.time(), 'timer': timer})
        self.log_message('LiveProbe: ready (%s), commands in %s' % (timer, PROBE_DIR))

    def disconnect(self):
        self._running = False
        if self._timer is not None:
            self._timer.stop()
        ControlSurface.disconnect(self)

    # ------------------------------------------------------------ plumbing --
    def _tick(self):
        if not self._running:
            return
        try:
            self._poll()
        except Exception:
            self.log_message(traceback.format_exc())

    def _schedule(self):
        # Live doesn't tick a control surface with no MIDI ports, so
        # schedule_message never fires here; Live's own timer does (Push 2's
        # script uses it the same way)
        try:
            self._timer = Live.Base.Timer(callback=self._tick, interval=50, repeat=True)
            self._timer.start()
            return 'Live.Base.Timer'
        except Exception:
            self.log_message(traceback.format_exc())

        def poll(*_ignored):
            self._tick()
            if self._running:
                self.schedule_message(1, poll)
        self.schedule_message(1, poll)
        return 'schedule_message'

    def _poll(self):
        names = sorted(n for n in os.listdir(PROBE_DIR) if n.startswith('cmd-') and n.endswith('.json'))
        for name in names:
            path = os.path.join(PROBE_DIR, name)
            try:
                with open(path) as f:
                    cmd = json.load(f)
            except (OSError, ValueError):
                continue                    # still being written
            os.remove(path)
            res = {'id': cmd.get('id'), 'cmd': cmd.get('cmd')}
            try:
                res['result'] = getattr(self, '_cmd_' + cmd['cmd'])(**cmd.get('args', {}))
                res['ok'] = True
            except Exception as e:
                res['ok'], res['error'] = False, '%s: %s' % (type(e).__name__, e)
                self.log_message(traceback.format_exc())
            res['firstloop'] = self._firstloop_state()
            self._write('res-%s.json' % cmd.get('id'), res)

    def _write(self, name, data):
        tmp = os.path.join(PROBE_DIR, name + '.tmp')
        with open(tmp, 'w') as f:
            json.dump(data, f, indent=1, default=str)
        os.replace(tmp, os.path.join(PROBE_DIR, name))

    def _firstloop(self):
        for obj in gc.get_objects():
            if type(obj).__name__ == 'FirstLoop' and hasattr(obj, '_buttons') and getattr(obj, '_polling', False):
                return obj
        raise RuntimeError('FirstLoop is not running')

    def _firstloop_state(self):
        try:
            fl = self._firstloop()
        except RuntimeError:
            return None
        take = fl._take
        return {'message': fl._message,
                'take': None if take is None else {
                    'set_tempo': take.get('set_tempo'), 'closed': 'closed_at' in take,
                    'track': _name(take.get('track'))}}

    def _track(self, track):
        song = self.song()
        if track in (None, 'selected'):
            return song.view.selected_track
        tracks = list(song.tracks)
        if isinstance(track, int):
            return tracks[track]
        for t in tracks:
            if t.name == track:
                return t
        for t in tracks:
            if track.lower() in t.name.lower():
                return t
        raise ValueError('no track %r' % track)

    def _listener(self, msg_type, channel, ident):
        for element, listener in self._firstloop()._buttons:
            if (element.message_type(), element.message_channel(), element.message_identifier()) ==                     (msg_type, channel, ident):
                return listener
        raise ValueError('FirstLoop has nothing on channel %d, %d' % (channel + 1, ident))

    # ------------------------------------------------------------ commands --
    def _cmd_state(self):
        song = self.song()
        tracks = []
        for t in song.tracks:
            slots = []
            for i, s in enumerate(t.clip_slots):
                if s.has_clip:
                    slots.append(dict(_clip(s.clip), slot=i))
            tracks.append({'name': t.name, 'arm': _attr(t, 'arm'), 'playing_slot': t.playing_slot_index,
                           'fired_slot': _attr(t, 'fired_slot_index'), 'clips': slots})
        return {'tempo': song.tempo, 'is_playing': song.is_playing, 'song_time': song.current_song_time,
                'selected_track': _name(song.view.selected_track), 'tracks': tracks,
                'clip_trigger_quantization': str(song.clip_trigger_quantization)}

    def _cmd_press(self, pad, release=True):
        fl = self._firstloop()
        bank, n = pad[0].upper(), int(pad[1:])
        note = 35 + n + 16 * 'ABC'.index(bank)
        msg_type = MIDI_NOTE_TYPE if fl._cfg['trigger_type'] == 'note' else MIDI_CC_TYPE
        listener = self._listener(msg_type, fl._cfg['channel'] - 1, note)
        listener(100)
        if release:
            listener(0)
        return fl._message

    def _cmd_turn(self, knob, value):
        fl = self._firstloop()
        i = 'ABC'.index(knob[0].upper()) * 6 + int(knob[1:]) - 1
        self._listener(MIDI_CC_TYPE, fl._cfg['knob_channel'] - 1, fl._cfg['knob_ccs'][i])(value)
        return fl._message

    def _cmd_select(self, track):
        self.song().view.selected_track = self._track(track)
        return _name(self.song().view.selected_track)

    def _cmd_delete_clip(self, track='selected', slot=None):
        # slot None: the clip that is recording or playing on the track
        t = self._track(track)
        slots = list(t.clip_slots)
        if slot is None:
            busy = [s for s in slots if s.has_clip and (s.clip.is_recording or s.clip.is_playing)]
            if not busy:
                raise ValueError('nothing recording or playing on %s' % t.name)
            target = busy[0]
        else:
            target = slots[slot]
        target.delete_clip()
        return t.name

    def _cmd_delete_track(self, track='selected'):
        song = self.song()
        t = self._track(track)
        song.delete_track(list(song.tracks).index(t))
        return _name(song.view.selected_track)

    def _cmd_stop(self):
        song = self.song()
        _stop_clips_now(song)
        song.stop_playing()
        return True

    def _cmd_tempo(self, bpm):
        self.song().tempo = bpm
        return self.song().tempo

    def _cmd_clear(self, keep=None):
        # a clean test set: transport stopped, no clips, and only the tracks
        # named in keep (all tracks if keep is None)
        song = self.song()
        _stop_clips_now(song)
        song.stop_playing()
        for t in list(song.tracks)[::-1]:
            if keep is not None and t.name not in keep and len(song.tracks) > 1:
                song.delete_track(list(song.tracks).index(t))
                continue
            for s in t.clip_slots:
                if s.has_clip:
                    s.delete_clip()
        return [t.name for t in song.tracks]


def _stop_clips_now(song):
    # unquantized: a quantized stop waits for the next launch line, and with
    # the transport stopped right after, it stays pending and its stop
    # buttons blink
    try:
        song.stop_all_clips(False)
    except Exception:
        song.stop_all_clips()


def _name(obj):
    try:
        return obj.name
    except Exception:
        return None


def _attr(obj, name, default=None):
    try:
        return getattr(obj, name)
    except Exception:
        return default


def _clip(c):
    d = {}
    for k in ('name', 'length', 'loop_start', 'loop_end', 'start_marker', 'end_marker', 'looping',
              'is_recording', 'is_playing', 'is_audio_clip', 'playing_position'):
        d[k] = _attr(c, k)
    if d['is_audio_clip']:
        d['warping'] = _attr(c, 'warping')
        try:
            d['warp_markers'] = [(round(m.beat_time, 4), round(m.sample_time, 4)) for m in c.warp_markers]
        except Exception as e:
            d['warp_markers'] = 'error: %s' % e
    return d
