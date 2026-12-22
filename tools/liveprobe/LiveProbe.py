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
import sys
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
                    'track': _name(take.get('track')), 'mode': take.get('mode'),
                    'waiting': 'start_at' in take, 'start_beat': take.get('start_beat'),
                    'top': take.get('top'), 'end_at': take.get('end_at'), 'stop_at': take.get('stop_at'),
                    'start_at': take.get('start_at'), 'blink_start': take.get('blink_start'),
                    'blink_stop': take.get('blink_stop'), 'live_stops': take.get('live_stops', False),
                    'live_starts': take.get('live_starts', False)}}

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
                           'triggered_slots': [i for i, s in enumerate(t.clip_slots) if _attr(s, 'is_triggered')],
                           'fired_slot': _attr(t, 'fired_slot_index'), 'clips': slots,
                           'monitoring': _attr(t, 'current_monitoring_state'),
                           'arrangement': _arrangement(t), 'take_lanes': _take_lanes(t)})
        return {'tempo': song.tempo, 'is_playing': song.is_playing, 'song_time': song.current_song_time,
                'record_mode': _attr(song, 'record_mode'), 'back_to_arranger': _attr(song, 'back_to_arranger'),
                'automation_arm': _attr(song, 'session_automation_record'),
                'arrangement_overdub': _attr(song, 'arrangement_overdub'),
                'session_record': _attr(song, 'session_record'),
                'selected_track': _name(song.view.selected_track), 'tracks': tracks,
                'clip_trigger_quantization': str(song.clip_trigger_quantization)}

    def _cmd_arrange(self, on):
        # Arrangement Record on (starting the transport) or off
        song = self.song()
        song.record_mode = bool(on)
        if on and not song.is_playing:
            song.continue_playing()
        return song.record_mode

    def _cmd_play_arrangement(self, at):
        # play what the arrangement has, from beat at, with its automation
        song = self.song()
        song.record_mode = False
        _stop_clips_now(song)
        song.stop_playing()
        song.back_to_arranger = False
        try:
            song.re_enable_automation()
        except Exception:
            self.log_message(traceback.format_exc())
        song.continue_playing()             # it resumes where it stopped,
        song.current_song_time = float(at)  # so jump once it plays
        return song.current_song_time

    SONG_KEYS = ('record_mode', 'session_automation_record', 'arrangement_overdub', 'session_record',
                 'back_to_arranger', 'current_song_time', 'tempo', 'metronome')
    TRACK_KEYS = ('arm', 'current_monitoring_state', 'mute')

    def _cmd_song(self, key, value):
        # set one of a few song switches
        if key not in self.SONG_KEYS:
            raise KeyError(key)
        song = self.song()
        setattr(song, key, value)
        return getattr(song, key)

    def _cmd_track(self, track, key, value):
        # set one of a few track switches
        if key not in self.TRACK_KEYS:
            raise KeyError(key)
        t = self._track(track)
        setattr(t, key, value)
        return getattr(t, key)

    def _cmd_quantization(self, name):
        # launch quantization by name: q_no_q, q_bar, q_4_bars, ...
        song = self.song()
        song.clip_trigger_quantization = getattr(Live.Song.Quantization, name)
        return str(song.clip_trigger_quantization)

    def _cmd_time(self):
        return self.song().current_song_time

    def _cmd_later(self, ms, cmds):
        # a batch of commands ms milliseconds from now (Live's timer); what
        # it did is in the state's 'later' afterwards
        def run():
            try:
                self._later_result = {'time': self.song().current_song_time, 'result': self._cmd_batch(cmds)}
            except Exception as e:
                self._later_result = {'error': '%s: %s' % (type(e).__name__, e)}
        self._later_result = None
        self._later_timer = Live.Base.Timer(callback=run, interval=int(ms), repeat=False)
        self._later_timer.start()
        return self.song().current_song_time

    def _cmd_later_result(self):
        return getattr(self, '_later_result', None)

    def _cmd_batch(self, cmds):
        # several of these commands one after the other in the same tick of
        # Live, as a script does them (cmds: [{'cmd': ..., 'args': {...}}])
        out = []
        for c in cmds:
            if c['cmd'] == 'batch':
                raise ValueError('no batch in a batch')
            out.append(getattr(self, '_cmd_' + c['cmd'])(**c.get('args', {})))
        return out

    def _cmd_api(self):
        # the names Live's Python API offers on a song, track, slot and clip
        def names(cls):
            return sorted(n for n in dir(cls) if not n.startswith('_'))
        return {'Song': names(Live.Song.Song), 'Track': names(Live.Track.Track),
                'ClipSlot': names(Live.ClipSlot.ClipSlot), 'Clip': names(Live.Clip.Clip),
                'TakeLane': names(Live.TakeLane.TakeLane) if hasattr(Live, 'TakeLane') else None}

    def _cmd_clear_lanes(self, track):
        # delete the clips in a track's take lanes; says which way worked
        t = self._track(track)
        done = []
        for i, lane in enumerate(_list(t, 'take_lanes')):
            for clip in _list(lane, 'arrangement_clips'):
                for how, fn in (('track.delete_clip', lambda c: t.delete_clip(c)),
                                ('lane.delete_clip', lambda c: lane.delete_clip(c))):
                    try:
                        fn(clip)
                        done.append((i, how))
                        break
                    except Exception as e:
                        done.append((i, how, '%s: %s' % (type(e).__name__, e)))
        return {'tried': done, 'left': _take_lanes(t),
                'lane_api': sorted(n for n in dir(_list(t, 'take_lanes')[0]) if not n.startswith('_'))
                if _list(t, 'take_lanes') else []}

    def _cmd_fire(self, track, slot):
        # launch a clip slot, as clicking it would (an empty slot on an armed
        # track records); slot -1 stops the track
        t = self._track(track)
        if slot < 0:
            t.stop_all_clips()
        else:
            list(t.clip_slots)[slot].fire()
        return t.name

    def _cmd_jump(self, track, beats, slot=0):
        # move a playing clip's position by some beats (Clip.move_playing_pos)
        song = self.song()
        clip = list(self._track(track).clip_slots)[slot].clip
        before = (song.current_song_time, clip.playing_position)
        clip.move_playing_pos(beats)
        return {'before': before, 'warping': _attr(clip, 'warping')}

    def _cmd_setting(self, key, value):
        # one FirstLoop setting, until Live restarts or settings.json changes
        fl = self._firstloop()
        if key not in fl._cfg:
            raise KeyError(key)
        old, fl._cfg[key] = fl._cfg[key], value
        return old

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

    def _cmd_seam(self, track, notes, start, length, window):
        # a new MIDI clip with these notes ([pitch, time, duration,
        # velocity]), its ends joined by FirstLoop's _join_seam; the notes it
        # has then. The clip is deleted again.
        t = self._track(track)
        slot = next(s for s in t.clip_slots if not s.has_clip)
        slot.create_clip(float(start + length + 1))
        try:
            clip = slot.clip
            clip.add_new_notes(tuple(Live.Clip.MidiNoteSpecification(
                pitch=p, start_time=float(s), duration=float(d), velocity=float(v)) for p, s, d, v in notes))
            module = sys.modules[type(self._firstloop()).__module__]
            joined = module._join_seam(clip, float(start), float(length), float(window))
            got = sorted([n.pitch, round(n.start_time, 6), round(n.duration, 6), n.velocity]
                         for n in clip.get_notes_extended(0, 128, -10000.0, 100000.0))
        finally:
            slot.delete_clip()
        return {'joined': joined, 'notes': got}

    def _cmd_midi_rig(self):
        # three new MIDI tracks: "Rig play" feeds "Rig take", and "Rig heard"
        # records what "Rig take" puts out, so a test can play a take and
        # see what Live played back (clear with keep removes them). midi_wire
        # connects them, in a later command: Live offers a new track as an
        # input only a moment after it's made
        song = self.song()
        for name in ('Rig play', 'Rig take', 'Rig heard'):
            song.create_midi_track(-1)
            song.tracks[-1].name = name
        return [t.name for t in song.tracks[-3:]]

    def _cmd_midi_wire(self):
        for name, source in (('Rig take', 'Rig play'), ('Rig heard', 'Rig take')):
            t = self._track(name)
            t.input_routing_type = next(r for r in t.available_input_routing_types
                                        if r.display_name.endswith(source))
        self._track('Rig heard').arm = True
        return True

    def _cmd_midi_clip(self, track, slot, length, notes, looping=False):
        # a MIDI clip with these notes ([pitch, time, duration, velocity])
        s = self._track(track).clip_slots[slot]
        s.create_clip(float(length))
        s.clip.looping = looping
        s.clip.add_new_notes(tuple(Live.Clip.MidiNoteSpecification(
            pitch=p, start_time=float(t), duration=float(d), velocity=float(v)) for p, t, d, v in notes))
        return s.clip.name

    def _cmd_notes(self, track, slot):
        clip = self._track(track).clip_slots[slot].clip
        return {'notes': sorted([round(n.start_time, 4), n.pitch, round(n.duration, 4), n.velocity]
                                for n in clip.get_notes_extended(0, 128, -10000.0, 100000.0)),
                'position': clip.playing_position, 'song_time': self.song().current_song_time}

    def _cmd_tempo(self, bpm):
        self.song().tempo = bpm
        return self.song().tempo

    def _cmd_clear(self, keep=None, arrangement=False):
        # a clean test set: transport stopped, no clips, and only the tracks
        # named in keep (all tracks if keep is None); arrangement: its clips
        # go too, and the song goes back to the start
        song = self.song()
        song.record_mode = False
        _stop_clips_now(song)
        song.stop_playing()
        if arrangement:
            for t in song.tracks:
                for clip in _list(t, 'arrangement_clips'):
                    t.delete_clip(clip)
            song.current_song_time = 0.0
        for t in list(song.tracks)[::-1]:
            if keep is not None and t.name not in keep and len(song.tracks) > 1:
                song.delete_track(list(song.tracks).index(t))
                continue
            for s in t.clip_slots:
                if s.has_clip:
                    s.delete_clip()
        return [t.name for t in song.tracks]


def _list(obj, name):
    try:
        return list(getattr(obj, name))
    except Exception:
        return []


def _arrangement(track):
    clips = []
    for c in _list(track, 'arrangement_clips'):
        d = {'name': c.name, 'start': c.start_time, 'end': c.end_time, 'muted': _attr(c, 'muted'),
             'audio': c.is_audio_clip, 'looping': _attr(c, 'looping'),
             'loop': [_attr(c, 'loop_start'), _attr(c, 'loop_end')]}
        if c.is_audio_clip:
            d['file'] = _attr(c, 'file_path')
            d['warping'] = _attr(c, 'warping')
        clips.append(d)
    return clips


def _take_lanes(track):
    lanes = []
    for lane in _list(track, 'take_lanes'):
        lanes.append({'name': _attr(lane, 'name'),
                      'clips': [[c.start_time, c.end_time, c.name] for c in _list(lane, 'arrangement_clips')]})
    return lanes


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
              'is_recording', 'is_playing', 'is_triggered', 'is_audio_clip', 'playing_position'):
        d[k] = _attr(c, k)
    if d['is_audio_clip']:
        d['warping'] = _attr(c, 'warping')
        try:
            d['warp_markers'] = [(round(m.beat_time, 4), round(m.sample_time, 4)) for m in c.warp_markers]
        except Exception as e:
            d['warp_markers'] = 'error: %s' % e
    return d
