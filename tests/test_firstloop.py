"""Tests for firstloop/ against a small simulated Live (tests/mock).

Run from the repo root with any Python 3:
    python tests/test_firstloop.py

The mock's schedule_message calls callbacks the way Live does (no argument
when the parameter is None); the first real-Live bug came from not doing so.
"""
import copy
import json
import math
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'mock'))
sys.path.insert(1, os.path.dirname(HERE))
import _Framework.ButtonElement as BE  # noqa: E402
import _Framework.EncoderElement as EE  # noqa: E402
import Live  # noqa: E402
import firstloop  # noqa: E402,F401  the package Live loads
import firstloop.FirstLoop as FL  # noqa: E402
import firstloop.settings as S  # noqa: E402


# ------------------------------------------------------------ simulated Live --
class Note:
    ids = [0]

    def __init__(self, t, d, pitch=60, velocity=100):
        self.start_time, self.duration, self.pitch, self.velocity = t, d, pitch, velocity
        Note.ids[0] += 1
        self.note_id = Note.ids[0]

    def __repr__(self):
        return 'Note(%g, %g, %d, %d)' % (self.start_time, self.duration, self.pitch, self.velocity)


class Param:
    def __init__(self, value, lo=0.0, hi=1.0, name='Volume'):
        self.value, self.min, self.max, self.name = value, lo, hi, name

    def str_for_value(self, v):
        return '%.2f' % v


class Clip:
    is_midi_clip = True

    def __init__(self):
        self.is_recording = True
        self.pitch_coarse = 0
        self.notes = [Note(0, .5)]
        self.loop_start = self.loop_end = self.start_marker = self.end_marker = 0
        self.looping = False
        self.playing = True
        self.song, self.t0 = None, 0.0     # set by Slot.fire, for the playing position
        self.launched = None                # (song beat, clip beat) it last played from

    @property
    def start_marker(self):
        return self._start_marker

    @start_marker.setter
    def start_marker(self, beat):
        # moving the start marker of a clip that plays moves what it plays
        # as far (seen in Live 12.4, MIDI and audio)
        if getattr(self, 'launched', None) and self.is_playing:
            at, pos = self.launched
            self.launched = (at, pos + beat - self._start_marker)
        self._start_marker = beat

    @property
    def is_playing(self):
        return self.playing and not self.is_recording

    @property
    def playing_position(self):
        now = self.song.current_song_time if self.song else 0.0
        if self.is_recording:
            return now - self.t0
        length = self.loop_end - self.loop_start
        if self.launched is None or length <= 0:
            return self.loop_start
        # counted from its launch, so a new loop length moves a clip that
        # has gone round (seen in Live 12.4)
        at, pos = self.launched
        return self.loop_start + (pos - self.loop_start + now - at) % length

    def get_notes_extended(self, pitch, pitches, at, span):
        # copies, as Live's are: a change counts once it's applied
        return [copy.copy(n) for n in self.notes
                if pitch <= n.pitch < pitch + pitches and at <= n.start_time < at + span]

    def apply_note_modifications(self, notes):
        changed = dict((n.note_id, n) for n in notes)
        self.notes = [changed.get(n.note_id, n) for n in self.notes]

    def remove_notes_by_id(self, ids):
        self.notes = [n for n in self.notes if n.note_id not in ids]

    def fire(self):
        self.playing = True
        if self.song:
            self.launched = (self.song.current_song_time, self.start_marker)

    def move_playing_pos(self, beats):
        at, pos = self.launched
        self.launched = (at, pos + beats)


class AudioClip(Clip):
    """Audio recorded at `tempo`, as Live 12.4 has it (seen with LiveProbe):
    a warp marker at the start, and a shadow marker 1/32 beat after the last
    real marker that plays on at the recording tempo and can't be moved.
    Markers past the end of the audio are refused, and the audio ends a
    little before the clip's loop_end says. end_marker: also a real marker
    at the end of the audio; refuse: no marker can be added."""
    is_midi_clip = False
    sample_rate = 44100

    def __init__(self, tempo, end_marker=False, refuse=False):
        Clip.__init__(self)
        self.warping, self.tempo, self.end, self.refuse = True, tempo, end_marker, refuse
        self.real = None                    # [beat, seconds into the audio]

    def markers(self):
        if self.real is None:               # made when the recording ends
            self.secs = self.loop_end * 60.0 / self.tempo - 0.002
            self.sample_length = int(self.secs * self.sample_rate)
            self.real = [[0.0, 0.0]] + ([[self.secs * self.tempo / 60.0, self.secs]] if self.end else [])
        b, s = self.real[-1]
        return self.real + [[b + 0.03125, s + 0.03125 * 60.0 / self.tempo]]

    @property
    def warp_markers(self):
        return [Live.Clip.WarpMarker(b, s) for b, s in self.markers()]

    def move_warp_marker(self, beat, distance):
        m = self.markers()
        i = [b for b, _ in m].index(beat)
        if i == len(m) - 1:
            raise RuntimeError("The shadow marker can't be moved.")
        self.real[i][0] = beat + distance
        self.real.sort()

    def add_warp_marker(self, marker):
        self.markers()
        if self.refuse or marker.sample_time > self.sample_length / float(self.sample_rate):
            raise RuntimeError('Warp marker sample time is out of range.')
        self.real.append([marker.beat_time, marker.sample_time])
        self.real.sort()

    def seconds_at(self, beat):
        m = self.markers()
        for (b1, s1), (b2, s2) in zip(m, m[1:]):
            if beat <= b2 or [b2, s2] == m[-1]:
                return s1 + (beat - b1) * (s2 - s1) / (b2 - b1)


QUANT_BEATS = {'q_bar': 4.0, 'q_2_bars': 8.0, 'q_4_bars': 16.0, 'q_8_bars': 32.0,
               'q_quarter': 1.0, 'q_eight': 0.5, 'q_sixtenth': 0.25}


class Slot:
    def __init__(self, song):
        self.song, self._clip = song, None
        self.pending = None                 # song beat of a quantized launch Live waits for
        self.quantized = []                 # (quantization, line) of each quantized fire

    @property
    def clip(self):
        # a quantized launch happens on its line, once the song gets there
        if self.pending is not None and self.song.current_song_time >= self.pending:
            at, self.pending = self.pending, None
            self._act(at)
        return self._clip

    @clip.setter
    def clip(self, clip):
        self._clip = clip

    @property
    def has_clip(self):
        return self.clip is not None

    @property
    def is_triggered(self):
        self.clip
        return self.pending is not None

    def fire(self):
        q = self.song.clip_trigger_quantization
        if q in QUANT_BEATS:
            size = QUANT_BEATS[q]
            self.pending = (int(self.song.current_song_time / size + 1e-9) + 1) * size
            self.quantized.append((q, self.pending))
            return
        # unquantized: replaces a pending launch, and like Live acts
        # song.lag beats after the fire
        self.clip
        self.pending = None
        self._act(self.song.current_song_time + self.song.lag)

    def _act(self, now):
        if self._clip is None:
            self.clip = Clip()
            self.t0 = self.clip.t0 = now
            self.song.is_playing = True
        elif self.clip.is_recording:
            # the recording ends and the clip loops on from its loop's
            # start (seen in Live 12.4), wherever it was recorded
            self.clip.loop_end = self.clip.end_marker = now - self.t0
            self.clip.launched = (now, self.clip.loop_start)
        else:
            self.clip.playing = True        # a launch: from its start marker
            self.clip.launched = (now, self.clip.start_marker)
        self.clip.song = self.song

    def stop(self):
        if self.clip:
            self.clip.is_recording = self.clip.playing = False

    def delete_clip(self):
        self.clip = None


class Track:
    can_be_armed = True

    def __init__(self, name, song):
        self.name, self.arm, self.mute = name, False, False
        self.clip_slots = [Slot(song) for _ in range(4)]
        self.arrangement_clips = ['arr1', 'arr2']
        self.mixer_device = type('Mixer', (), {})()
        self.mixer_device.volume = Param(0.85)
        self.mixer_device.sends = [Param(0.0, name='A'), Param(0.0, name='B')]
        self.devices = []

    @property
    def playing_slot_index(self):
        for i, s in enumerate(self.clip_slots):
            if s.clip and s.clip.playing:
                return i
        return -1

    def delete_clip(self, clip):
        self.arrangement_clips.remove(clip)

    def stop_all_clips(self):
        self.stopped = True
        for s in self.clip_slots:
            s.pending = None                # a newer launch on the track replaces a pending one


class Scene:
    def __init__(self, name):
        self.name, self.fired = name, 0

    def fire(self):
        self.fired += 1


class Song:
    signature_numerator = signature_denominator = 4

    def __init__(self, tempo=125.0):
        self.clip_trigger_quantization = 'q_bar'
        self.midi_recording_quantization = 'rec_q_sixtenth'
        self.tempo, self.current_song_time, self.is_playing = tempo, 100.0, True
        self.lag = 0.0                      # beats Live takes to act on a fire
        self.tracks = [Track(n, self) for n in ('Drums - Organic', 'Mic - Clean', 'S61 - Keys')]
        self.scenes = [Scene(str(i)) for i in range(4)]
        self.view = type('View', (), {})()
        self.view.selected_track, self.view.selected_scene = self.tracks[0], self.scenes[0]
        self.master_track = Track('Master', self)
        self.return_tracks = [Track('Reverb', self), Track('Delay', self)]
        self.metronome, self.can_undo, self.undone, self.stopped = False, True, 0, 0

    @property
    def visible_tracks(self):
        return self.tracks

    def undo(self):
        self.undone += 1

    def stop_all_clips(self):
        self.stopped += 1

    def duplicate_track(self, i):
        src = self.tracks[i]
        t = Track(src.name, self)
        t.arm = src.arm
        for a, b in zip(src.clip_slots, t.clip_slots):
            if a.clip:
                b.clip = copy.copy(a.clip)
        t.arrangement_clips = list(src.arrangement_clips)
        self.tracks.insert(i + 1, t)

    def capture_and_insert_scene(self):
        i = self.scenes.index(self.view.selected_scene)
        scene = Scene('')
        self.scenes.insert(i + 1, scene)
        self.view.selected_scene = scene


class Instance:
    def __init__(self, song):
        self.song = song


def setup(tempo=125.0, settings=None):
    BE.REG.clear()
    EE.KNOBS.clear()
    tmp = tempfile.mkdtemp()                # never touch the real settings/status
    S.SETTINGS_PATH = os.path.join(tmp, 'settings.json')
    S.STATUS_PATH = os.path.join(tmp, 'status', 'status.json')
    if settings is not None:
        write_settings(settings)
    LAUNCHES.clear()
    FL._launch_panel = LAUNCHES.append      # never start a real panel from the tests
    song = Song(tempo)
    fl = FL.create_instance(Instance(song))
    fl._pedal = FakePedal()                 # never read the real pedal from the tests
    return song, fl


def tick(fl, n=1):
    # Live's fine timer: reads the pedal, starts and ends takes
    for _ in range(n):
        fl._pedal_timer.tick()


LAUNCHES = []


def press(fl, song, pad, track=None, bank='A'):
    if track is not None:
        song.view.selected_track = track
    BE.REG[FL._note(bank, pad)].l(100)
    return fl.msgs[-1]


KNOB_CC = dict(('%s%d' % ('ABC'[i // 6], i % 6 + 1), cc) for i, cc in enumerate(S.DEFAULTS['knob_ccs']))


def turn(fl, knob, *values):
    for v in values:
        EE.KNOBS[KNOB_CC[knob]].l(v)
    return fl.msgs[-1]


def write_settings(values):
    with open(S.SETTINGS_PATH, 'w') as f:
        json.dump(values, f)
    st = os.stat(S.SETTINGS_PATH)           # make sure the change is seen
    os.utime(S.SETTINGS_PATH, ns=(st.st_atime_ns, st.st_mtime_ns + 1000000))


def status(fl):
    fl.run_polls()
    with open(S.STATUS_PATH) as f:
        return json.load(f)


def play(song, secs):
    song.current_song_time += secs * song.tempo / 60


def settle(fl, song):
    # play on to where a closing take ends, then let Live finish recording
    take = fl._take
    if take is not None and 'end_at' in take and 'closed_at' not in take:
        ends = take['end_at'] if 'line' not in take else take['line']
        while song.current_song_time < ends - 0.02:     # Live's timer: every 10 ms
            left = ends - song.current_song_time
            song.current_song_time += 0.02 if left < 1.5 else left - 1.0
            tick(fl)
        song.current_song_time = max(song.current_song_time, ends)
        tick(fl)
    for t in song.tracks:
        for s in t.clip_slots:
            if s.clip:
                s.clip.is_recording = False
    fl.run_scheduled()
    tick(fl, 40)


# --------------------------------------------------------------------- tests --
def test_first_loop_sets_tempo_and_fits_notes():
    song, fl = setup(tempo=530.9)
    drums = song.tracks[0]
    press(fl, song, 16, drums)
    assert song.clip_trigger_quantization == 'q_no_q'
    play(song, 8.0)
    slot = drums.clip_slots[0]
    slot.clip.notes = [Note(0, .5), Note(530.9 / 60 * 2, .5), Note(530.9 / 60 * 7.9, .2)]
    press(fl, song, 16)
    settle(fl, song)
    assert abs(song.tempo - 120.0) < 1e-6
    assert [round(n.start_time, 3) for n in slot.clip.notes] == [0.0, 4.0, 15.8]
    assert slot.clip.loop_end == 16.0 and slot.clip.looping
    assert (song.clip_trigger_quantization, song.midi_recording_quantization) == ('q_bar', 'rec_q_sixtenth')
    assert fl._take is None


def record_audio(tempo, **kw):
    song, fl = setup(tempo=tempo)
    mic = song.tracks[1]
    press(fl, song, 16, mic)
    slot = mic.clip_slots[0]
    slot.clip = AudioClip(tempo, **kw)
    play(song, 8.0)                         # 4 bars at 120
    press(fl, song, 16)
    settle(fl, song)
    return song, fl, slot.clip


def test_first_audio_loop_keeps_its_speed():
    # recorded slower and faster than it ends up, with and without a real
    # marker at the end of the audio
    for tempo in (150.0, 100.0, 117.5, 999.0):
        for kw in ({}, {'end_marker': True}):
            song, fl, clip = record_audio(tempo, **kw)
            assert abs(song.tempo - 120.0) < 1e-6, (tempo, kw)
            assert clip.warping and clip.looping and clip.loop_end == 16.0
            assert not any('not fitted' in m for m in fl.msgs), (tempo, kw, fl.msgs[-1])
            # the audio plays at its own speed, 0.5 s a beat at 120 BPM, to
            # within a few ms at the loop's end
            for beat, within in ((1.0, 1e-6), (8.0, 1e-6), (15.9, 1e-6), (16.0, 0.01)):
                assert abs(clip.seconds_at(beat) - beat * 0.5) < within, (tempo, kw, beat, clip.markers())


def test_audio_loop_still_loops_when_no_marker_can_be_added():
    song, fl, clip = record_audio(100.0, refuse=True)
    assert clip.warping and clip.looping and clip.loop_end == 16.0
    assert any('not fitted to the new tempo' in m for m in fl.msgs)
    assert fl._take is None and song.clip_trigger_quantization == 'q_bar'


def test_a_close_before_live_starts_recording_cancels():
    # Live waits for the 4-bar line; stopping the empty slot wouldn't cancel
    # that, a stop of the track does
    song, fl = setup()
    drums, _, keys = song.tracks
    press(fl, song, 16, drums); play(song, 8); press(fl, song, 16); settle(fl, song)
    slot = keys.clip_slots[0]
    slot.fire = lambda: setattr(slot, 'pending', 1e9)   # a line it never reaches
    press(fl, song, 14, keys); play(song, 4)
    assert press(fl, song, 16).startswith('FirstLoop: cancelled - Live had not started recording yet')
    assert getattr(keys, 'stopped', False) and fl._take is None and slot.clip is None


def test_cancelling_a_pending_loop_keeps_the_loop_playing_on_its_track():
    # layers on the same track: relaunching the playing loop replaces the
    # pending recording, a stop would stop the loop too
    song, fl = setup(settings={'new_track_for_layers': False})
    drums = song.tracks[0]
    press(fl, song, 16, drums); play(song, 8); press(fl, song, 16); settle(fl, song)
    playing = drums.clip_slots[0]
    fired = []
    playing.clip.fire = lambda: fired.append(1)
    playing.fire = lambda: fired.append(1)
    slot = drums.clip_slots[1]
    slot.fire = lambda: setattr(slot, 'pending', 1e9)   # a line it never reaches
    press(fl, song, 14, drums); play(song, 4)
    assert press(fl, song, 16).startswith('FirstLoop: cancelled - Live had not started recording yet')
    assert fired and not getattr(drums, 'stopped', False)


def test_a_clip_shorter_than_the_presses_keeps_the_press_tempo():
    song, fl = setup()
    drums = song.tracks[0]
    press(fl, song, 16, drums); play(song, 8)
    drums.clip_slots[0].t0 = song.current_song_time - 1.0    # Live recorded just 1 beat
    press(fl, song, 16); settle(fl, song)
    assert abs(song.tempo - 120.0) < 1e-6 and 'BPM' in fl.msgs[-1] and '999' not in fl.msgs[-1]


def test_a_layer_waits_for_a_recording_that_wont_end():
    song, fl = setup()
    drums = song.tracks[0]
    press(fl, song, 16, drums); play(song, 8); press(fl, song, 16)
    fl.run_scheduled()                      # Live never ends the recording
    assert 'did not finish recording' in fl.msgs[-1]
    assert press(fl, song, 16) == 'FirstLoop: "Drums - Organic" was still recording - stopped it; press again for a new layer'
    assert len(song.tracks) == 3 and fl._take is None


def test_deleting_the_recording_clip_then_pressing_loop_records_again():
    song, fl = setup()
    drums = song.tracks[0]
    press(fl, song, 16, drums); play(song, 3)
    drums.clip_slots[0].delete_clip()       # deleted in Live instead of redo
    msg = press(fl, song, 16)               # before the panel's poll noticed
    assert msg.startswith('FirstLoop: recording the first loop on "Drums')
    assert drums.clip_slots[0].clip.is_recording and song.tempo == 125.0
    play(song, 8); press(fl, song, 16); settle(fl, song)
    assert abs(song.tempo - 120.0) < 1e-6 and drums.clip_slots[0].clip.looping


def test_a_count_in_is_not_a_deleted_clip():
    song, fl = setup()
    drums = song.tracks[0]
    slot = drums.clip_slots[0]
    slot.fire = lambda: setattr(slot, 'pending', 1e9)    # Live counts in first
    press(fl, song, 16, drums)
    assert status(fl)['state'] == 'recording_first'
    play(song, 0.5)
    assert press(fl, song, 16) == 'FirstLoop: cancelled'      # a quick second press still cancels


def test_a_deleted_recording_is_noticed_and_redo_records_it_again():
    song, fl = setup()
    drums, _, keys = song.tracks
    press(fl, song, 16, drums); play(song, 8); press(fl, song, 16); settle(fl, song)
    first = drums.clip_slots[0].clip
    press(fl, song, 14, keys); play(song, 2)
    status(fl)                              # the poll sees the clip ...
    keys.clip_slots[0].delete_clip()
    assert status(fl)['state'] == 'idle'    # ... and that it's gone
    assert fl.msgs[-1] == 'FirstLoop: the loop being recorded was deleted - press loop to record again'
    assert song.clip_trigger_quantization == 'q_bar'
    press(fl, song, 14, keys)               # the poll already forgot it: a fresh press
    keys.clip_slots[0].delete_clip()
    msg = press(fl, song, 15)               # redo, before the poll noticed
    assert msg.startswith('FirstLoop: recording on "S61')
    assert keys.clip_slots[0].clip.is_recording and drums.clip_slots[0].clip is first


def test_a_take_whose_track_was_deleted_is_forgotten():
    song, fl = setup()
    drums, mic, keys = song.tracks
    press(fl, song, 16, keys); play(song, 3)
    song.tracks.remove(keys)                # Live selects another track
    song.view.selected_track = mic
    msg = press(fl, song, 16)
    assert msg.startswith('FirstLoop: recording the first loop on "Mic')
    assert mic.clip_slots[0].clip.is_recording


def test_bar_count_adapts_to_bpm_range():
    _, fl = setup()
    assert fl._fit(4.0) == (2, 120.0)
    assert fl._fit(8.0) == (4, 120.0)
    assert fl._fit(20.0) == (8, 96.0)


def looping_first(tempo=125.0):
    """A 4-bar first loop at 120 BPM on the drums, looping (16 beats)."""
    song, fl = setup(tempo=tempo)
    drums = song.tracks[0]
    press(fl, song, 16, drums); play(song, 8); press(fl, song, 16); settle(fl, song)
    clip = drums.clip_slots[0].clip
    assert abs(song.tempo - 120.0) < 1e-6 and clip.loop_end == 16.0 and clip.is_playing
    # Live restarts it on the new bar 1 (the mock's recording hadn't ended
    # when FirstLoop fired it there), so its tops are on bar lines
    assert song.current_song_time % 4 == 0
    clip.launched = (song.current_song_time, 0.0)
    fl._remember(drums.clip_slots[0], first=True)   # where it plays now, for relaunches
    tick(fl)
    return song, fl, clip


def top_in(clip, song):
    """Song beat of the first loop's next top."""
    return song.current_song_time + 16.0 - clip.playing_position % 16.0


def in_step(clip, song, anchor, length):
    # where the clip plays now is where it was recorded, a whole number of
    # loops ago; the loop's start (its start marker) is the anchor
    want = clip.loop_start + (clip.start_marker - clip.loop_start + song.current_song_time - anchor) % length
    off = (clip.playing_position - want + length / 2) % length - length / 2
    return abs(off) < 1e-6


def test_loop_waits_for_the_top_and_ends_after_whole_loops():
    song, fl, first = looping_first()
    keys = song.tracks[2]
    play(song, 1.5)                         # 5 beats into the loop (bar 2)
    top = top_in(first, song)
    msg = press(fl, song, 16, keys)
    assert msg.startswith('FirstLoop: "S61 - Keys" records from the top of the loop, in')
    assert status(fl)['state'] == 'waiting' and keys.arm and not keys.clip_slots[0].has_clip
    slot = keys.clip_slots[0]
    # Live blinks the slot once it can be fired on a launch quantization
    # line at the top: the 2-bar line at 128 is in the way until it passes
    assert top == 136.0 and song.current_song_time == 123.0
    assert not slot.is_triggered and slot.quantized == []
    song.current_song_time = 128.5; tick(fl)
    assert slot.is_triggered and slot.quantized == [('q_2_bars', top)]
    assert song.clip_trigger_quantization == 'q_no_q'
    assert fl._take['live_starts']          # not a MIDI track: Live starts it on the line
    song.current_song_time = top - 0.1; tick(fl)
    assert not slot.has_clip                # not yet
    song.current_song_time = top; tick(fl)
    assert slot.has_clip and slot.clip.is_recording and status(fl)['state'] == 'recording'
    assert slot.clip.t0 == top and fl._take['start_beat'] == top
    assert song.clip_trigger_quantization == 'q_no_q'
    assert song.midi_recording_quantization == 'rec_q_sixtenth'   # later loops keep it
    song.current_song_time = top + 20       # into the second time round
    assert 'at the end of the loop' in press(fl, song, 16)
    assert status(fl)['state'] == 'closing'
    # Live ends it on the loop's end (168), blinking until then, once the
    # 8-bar line at 160 is out of the way
    assert len(slot.quantized) == 1 and not fl._take.get('live_stops')
    song.current_song_time = 160.5; tick(fl)
    assert slot.quantized[-1] == ('q_2_bars', top + 32) and fl._take['live_stops']
    assert 'closing' in press(fl, song, 16)  # a press meanwhile changes nothing
    song.current_song_time = top + 31.9; tick(fl)
    assert slot.clip.is_recording
    settle(fl, song)                        # plays on to the end of the second time round
    clip = slot.clip
    assert (clip.loop_start, clip.loop_end, clip.looping) == (0.0, 32.0, True)
    assert clip.start_marker == 0.0         # a relaunch (a section) starts on the top
    assert in_step(clip, song, top, 32.0)
    assert not any('moved' in m for m in fl.logs)   # in step at once: no jump
    play(song, 3.3)
    assert in_step(clip, song, top, 32.0)
    assert fl.msgs[-1] == 'FirstLoop: 2 x the loop on "S61 - Keys" - redo pad to record it again'
    assert song.clip_trigger_quantization == 'q_bar' and fl._take is None and fl._last_mode == 'top'


def test_closing_just_after_a_top_ends_on_it():
    song, fl, first = looping_first()
    keys = song.tracks[2]
    play(song, 1.5)
    top = top_in(first, song)
    press(fl, song, 16, keys)
    song.current_song_time = top; tick(fl)
    song.current_song_time = top + 16.6     # 0.6 beats late: the loop ends on the top just passed
    press(fl, song, 16)
    settle(fl, song)
    clip = keys.clip_slots[0].clip
    assert (clip.loop_start, clip.loop_end) == (0.0, 16.0)
    assert in_step(clip, song, top, 16.0)
    assert fl.msgs[-1].startswith('FirstLoop: 1 x the loop on "S61 - Keys"')


def test_a_press_just_after_the_top_waits_for_the_next_one():
    # starting at once missed what was played since the top, and the loop
    # jumped about half a beat as it closed (seen in Live)
    song, fl, first = looping_first()
    keys = song.tracks[2]
    top = top_in(first, song)
    song.current_song_time = top + 0.4      # a little late
    msg = press(fl, song, 16, keys)
    assert msg.startswith('FirstLoop: "S61 - Keys" records from the top of the loop, in')
    slot = keys.clip_slots[0]
    assert status(fl)['state'] == 'waiting' and not slot.has_clip and fl._take['top'] == top + 16
    assert press(fl, song, 16) == 'FirstLoop: cancelled - it had not started yet'   # time to change your mind
    assert keys.arm                         # still armed: play along to try things out
    press(fl, song, 16, keys)
    song.current_song_time = top + 16; tick(fl)
    assert slot.clip.is_recording and slot.clip.t0 == top + 16


def test_a_press_on_the_top_starts_at_once():
    song, fl, first = looping_first()
    keys = song.tracks[2]
    top = top_in(first, song)
    song.current_song_time = top + 0.001    # within the tick
    press(fl, song, 16, keys)
    assert keys.clip_slots[0].clip.is_recording and status(fl)['state'] == 'recording'
    assert fl._take['mode'] == 'top'


def test_pressing_again_while_waiting_for_the_top_cancels():
    song, fl, first = looping_first()
    keys = song.tracks[2]
    play(song, 1.5)
    press(fl, song, 16, keys)
    assert press(fl, song, 16) == 'FirstLoop: cancelled - it had not started yet'
    tick(fl, 5); song.current_song_time += 30; tick(fl)
    assert fl._take is None and not keys.clip_slots[0].has_clip
    assert song.clip_trigger_quantization == 'q_bar'


def test_loop_now_starts_at_the_press_and_ends_on_whole_bars():
    song, fl, first = looping_first()
    keys = song.tracks[2]
    play(song, 1.3)
    start = song.current_song_time
    msg = press(fl, song, 14, keys)
    assert msg == 'FirstLoop: recording on "S61 - Keys" - press again to close it (ends on a bar)'
    slot = keys.clip_slots[0]
    assert slot.clip.is_recording
    song.current_song_time = start + 9.5    # 2 bars and 1.5 beats: on to the end of bar 3
    assert 'at the end of the bar' in press(fl, song, 16)   # either loop job closes it
    settle(fl, song)
    clip = slot.clip
    assert (clip.loop_start, clip.loop_end) == (0.0, 12.0) and in_step(clip, song, start, 12.0)
    assert fl.msgs[-1] == 'FirstLoop: 3 bars on "S61 - Keys" - redo pad to record it again'
    assert fl._last_mode == 'now'


def test_a_late_close_trims_to_the_bar_just_passed_and_stays_in_step():
    song, fl, first = looping_first()
    keys = song.tracks[2]
    play(song, 1.3)
    start = song.current_song_time
    press(fl, song, 14, keys)
    song.current_song_time = start + 8.6    # 0.6 beats after bar 2 ended
    press(fl, song, 14)
    assert status(fl)['state'] == 'fitting'                 # ended at once
    settle(fl, song)
    clip = keys.clip_slots[0].clip
    assert (clip.loop_start, clip.loop_end) == (0.0, 8.0)
    assert in_step(clip, song, start, 8.0)  # not restarted from its beginning
    play(song, 2)
    assert in_step(clip, song, start, 8.0)


def test_loop_now_stays_in_step_when_live_acts_late():
    song, fl, first = looping_first()
    song.lag = 0.25                         # Live starts and ends a recording a little after the fire
    keys = song.tracks[2]
    play(song, 1.3)
    start = song.current_song_time
    press(fl, song, 14, keys)
    for _ in range(4):                      # FirstLoop reads where the audio really starts
        play(song, 0.5); tick(fl)
    song.current_song_time = start + 8.6    # a late close
    press(fl, song, 14)
    settle(fl, song)
    clip = keys.clip_slots[0].clip
    assert (clip.loop_start, clip.loop_end) == (0.0, 8.0)
    assert in_step(clip, song, start + 0.25, 8.0)       # with the audio, not the press
    play(song, 3.7)
    assert in_step(clip, song, start + 0.25, 8.0)
    assert fl._take is None and fl.msgs[-1].startswith('FirstLoop: 2 bars on')


def test_loop_from_the_top_stays_in_step_when_live_acts_late():
    song, fl, first = looping_first()
    song.lag = 0.25
    keys = song.tracks[2]
    play(song, 1.5)
    top = top_in(first, song)
    press(fl, song, 16, keys)
    song.current_song_time = top; tick(fl)
    origin = keys.clip_slots[0].clip.t0
    assert abs(origin - top - 0.25) < 0.05
    for _ in range(4):
        play(song, 0.5); tick(fl)
    song.current_song_time = top + 20
    press(fl, song, 16)
    settle(fl, song)
    clip = keys.clip_slots[0].clip
    assert (clip.loop_start, clip.loop_end) == (0.0, 32.0)
    assert in_step(clip, song, origin, 32.0)
    assert fl.msgs[-1].startswith('FirstLoop: 2 x the loop on')


def test_redo_records_again_the_same_way():
    song, fl, first = looping_first()
    keys = song.tracks[2]
    play(song, 1.5)
    press(fl, song, 16, keys)
    song.current_song_time = top_in(first, song); tick(fl)
    song.current_song_time += 16; press(fl, song, 16); settle(fl, song)
    play(song, 1.5)
    assert press(fl, song, 15).startswith('FirstLoop: "S61 - Keys" records from the top')


def test_loop_from_the_top_without_a_playing_first_loop_starts_at_once():
    song, fl, first = looping_first()
    first.playing = False                   # stopped in Live
    keys = song.tracks[2]
    play(song, 1.5)
    msg = press(fl, song, 16, keys)
    assert msg.endswith("(the first loop isn't playing, so from now)")
    assert keys.clip_slots[0].clip.is_recording

def test_arrangement_record_goes_on_after_bar_1_moves():
    # moving the song position stops Live's Arrangement Record from keeping
    # anything; FirstLoop switches it off and on after the jump, and sets
    # the tempo after it so the arrangement has the new tempo
    song, fl = setup()
    song.record_mode = True
    seen = []

    class Watch(type(song)):
        def __setattr__(self, name, value):
            if name in ('record_mode', 'current_song_time', 'tempo') and hasattr(self, 'record_mode'):
                seen.append(name if name != 'record_mode' else 'record_mode=%s' % value)
            object.__setattr__(self, name, value)
    song.__class__ = Watch
    drums = song.tracks[0]
    press(fl, song, 16, drums); play(song, 7.3)
    seen.clear()
    press(fl, song, 16)
    assert seen[:4] == ['current_song_time', 'record_mode=False', 'record_mode=True', 'tempo'], seen
    assert song.record_mode


def test_arming_a_track_to_record_at_once_with_arrangement_record_on():
    # Live doesn't record at once on a track armed in the same moment while
    # Arrangement Record is on; it is off while arming and launching
    song, fl = setup()
    song.record_mode = True
    seen = []

    class Watch(type(song)):
        def __setattr__(self, name, value):
            if name == 'record_mode' and hasattr(self, 'record_mode'):
                seen.append(value)
            object.__setattr__(self, name, value)
    song.__class__ = Watch
    drums = song.tracks[0]
    slot = drums.clip_slots[0]
    fire = slot.fire
    slot.fire = lambda: (seen.append('fire, armed %s' % drums.arm), fire())
    press(fl, song, 16, drums)
    assert seen == [False, 'fire, armed True', True] and song.record_mode
    slot.fire = fire
    seen.clear()
    press(fl, song, 15)                     # redo: the track is armed already
    assert seen == []
    play(song, 8); press(fl, song, 16); settle(fl, song)
    seen.clear()
    keys = song.tracks[2]
    press(fl, song, 16, keys)               # waits for the bar line: left alone
    assert keys.arm and seen == []


def tempo_lane(song, fl, bpm):
    # Live 12.4: switching Arrangement Record off makes Live play the
    # arrangement's tempo lane, which may have an old tempo; Live applies it
    # a moment later, between two of FirstLoop's ticks
    song.lane_due = False

    class Lane(type(song)):
        def __setattr__(self, name, value):
            if name == 'record_mode' and value is False and getattr(self, 'record_mode', False):
                object.__setattr__(self, 'lane_due', True)
            object.__setattr__(self, name, value)
    song.__class__ = Lane
    timer = fl._pedal_timer
    callback = timer.callback

    def live_then_firstloop():
        if song.lane_due:
            song.lane_due = False
            song.tempo = bpm
        callback()
    timer.callback = live_then_firstloop


def test_loop_now_on_an_unarmed_track_keeps_the_tempo_with_arrangement_record_on():
    # the left pedal on a track that isn't armed: Arrangement Record goes off
    # and on to record at once, and the tempo lane's old tempo must not stick
    song, fl, first = looping_first()       # the set was at 125 before the first loop
    song.record_mode = True
    tempo_lane(song, fl, 125.0)
    keys = song.tracks[2]
    assert not keys.arm
    press(fl, song, 14, keys)
    assert keys.clip_slots[0].clip.is_recording
    tick(fl)                                # Live plays the lane's 125, FirstLoop puts 120 back
    assert abs(song.tempo - 120.0) < 1e-6
    tick(fl, 5)
    assert abs(song.tempo - 120.0) < 1e-6 and song.record_mode


KICK, HAT, SNARE = 36, 42, 38


def notes_of(clip):
    return sorted((round(n.start_time, 6), n.pitch, n.velocity) for n in clip.notes)


def loop_notes(clip):
    # the notes by where they are in the loop, counted from its start (the start marker)
    length = clip.loop_end - clip.loop_start
    return sorted((round((n.start_time - clip.start_marker) % length, 6) % length, n.pitch, n.velocity)
                  for n in clip.notes)


def test_two_drums_at_both_ends_become_one_hit_each_on_the_start():
    # kick and hat together at the start (a little late) and at the end: the
    # kick a little early (inside the loop), the hat a little late (past it)
    clip = Clip()
    clip.notes = [Note(0.02, .1, KICK, 90), Note(0.03, .1, HAT, 80), Note(8.0, .1, SNARE),
                  Note(15.95, .1, KICK, 110), Note(16.08, .1, HAT, 70)]
    assert FL._join_seam(clip, 0.0, 16.0, 0.16) == 3
    # where they were hit, as loud as the louder
    assert notes_of(clip) == [(0.02, KICK, 110), (0.03, HAT, 80), (8.0, SNARE, 100)]


def test_seam_hits_before_the_start_or_after_the_end_still_play():
    clip = Clip()
    clip.notes = [Note(0.5, .1, KICK), Note(16.65, .1, HAT)]    # loop 0.6-16.6
    assert FL._join_seam(clip, 0.6, 16.0, 0.16) == 2
    assert notes_of(clip) == [(0.6, KICK, 100), (0.65, HAT, 100)]


def test_seam_leaves_notes_away_from_the_ends_alone():
    clip = Clip()
    clip.notes = [Note(0.0, .1, KICK), Note(0.25, .1, KICK), Note(15.75, .1, HAT), Note(12.0, .1, SNARE)]
    assert FL._join_seam(clip, 0.0, 16.0, 0.16) == 0
    assert notes_of(clip) == [(0.0, KICK, 100), (0.25, KICK, 100), (12.0, SNARE, 100), (15.75, HAT, 100)]


def test_seam_keeps_flams_and_pickups():
    clip = Clip()                           # loop 1-17: recorded from a beat before the top
    clip.notes = [Note(1.0, .1, SNARE, 110), Note(1.07, .1, SNARE, 60),     # a drag on the start
                  Note(16.87, .1, SNARE, 50),                               # a pickup, 65 ms before the end
                  Note(16.98, .1, HAT, 70)]                                 # no hat on the start
    before = notes_of(clip)
    assert FL._join_seam(clip, 1.0, 16.0, 0.16) == 0 and notes_of(clip) == before


def test_a_hit_cut_off_by_the_start_of_the_take_plays_where_it_was_hit():
    # Loop now pressed 28 ms after a hit that still sounds: Live records it
    # from the press; the same hit a loop later is in the right place
    clip = Clip()
    clip.notes = [Note(0.0, .04, HAT), Note(4.0, .1, HAT), Note(15.943, .1, HAT)]
    assert FL._join_seam(clip, 0.0, 16.0, 0.16) == 1
    assert notes_of(clip) == [(4.0, HAT, 100), (15.943, HAT, 100)]


def test_a_flam_into_the_start_goes_before_the_end():
    clip = Clip()
    clip.notes = [Note(0.94, .05, SNARE, 50), Note(1.0, .1, SNARE, 110)]    # loop 1-17
    FL._join_seam(clip, 1.0, 16.0, 0.16)
    assert notes_of(clip) == [(1.0, SNARE, 110), (16.94, SNARE, 50)]
    # both a little early: the later one is the hit on the start
    clip.notes = [Note(0.9, .05, SNARE, 50), Note(0.97, .1, SNARE, 110)]
    FL._join_seam(clip, 1.0, 16.0, 0.16)
    assert notes_of(clip) == [(1.0, SNARE, 110), (16.9, SNARE, 50)]


def midi(track):
    track.has_midi_input = True
    return track


def test_loop_now_on_midi_records_a_moment_past_the_end_and_joins_the_ends():
    song, fl, first = looping_first()
    keys = midi(song.tracks[2])
    play(song, 1.5)
    press(fl, song, 14, keys)               # the left pedal: records from here
    slot = keys.clip_slots[0]
    start = song.current_song_time
    assert start % 1 == 0
    song.current_song_time = start + 14
    msg = press(fl, song, 16)
    assert 'at the end of the bar' in msg
    take = fl._take
    # 80 ms past the end, then on to the next 1/16 line: Live ends it there
    assert take['end_at'] == start + 16 and take['line'] == take['stop_at'] == start + 16.25
    assert slot.is_triggered and slot.quantized[-1][1] > take['stop_at'] + 0.5     # blinks meanwhile
    # what was played: the kick a little early at the end, the hat a little
    # late (past the end)
    slot.clip.notes = [Note(8.0, .1, SNARE), Note(15.95, .1, KICK, 110), Note(16.06, .1, HAT)]
    song.current_song_time = start + 16.1; tick(fl)
    assert slot.quantized[-1] == ('q_sixtenth', start + 16.25) and slot.clip.is_recording
    assert slot.clip.loop_start == 0.25     # Live will play on from here, in step
    song.current_song_time = start + 16.25
    slot.clip.is_recording = False
    assert in_place(slot.clip, song, start, 16.0)       # before FirstLoop has done anything
    settle(fl, song)
    clip = slot.clip
    assert (clip.loop_start, clip.loop_end, clip.start_marker) == (0.0, 16.0, 0.0)
    assert notes_of(clip) == [(0.06, HAT, 100), (8.0, SNARE, 100), (15.95, KICK, 110)]
    assert in_step(clip, song, start, 16.0) and not any('moved' in m for m in fl.logs)


def in_place(clip, song, origin, length):
    # plays what was recorded a whole number of loops ago (clip beat 0 at origin)
    off = (clip.playing_position - (song.current_song_time - origin) + length / 2) % length - length / 2
    return abs(off) < 1e-6


def midi_take():
    """A Loop (from the top) on MIDI, waiting: song, fl, slot, top."""
    song, fl, first = looping_first()
    keys = midi(song.tracks[2])
    play(song, 1.5)
    top = top_in(first, song)
    press(fl, song, 16, keys)
    return song, fl, keys.clip_slots[0], top


def start_take(song, fl, slot, top):
    song.current_song_time = top - 1.5; tick(fl)
    assert slot.quantized[-1] == ('q_quarter', top - 1) and not slot.has_clip
    song.current_song_time = top - 1; tick(fl)
    assert slot.clip.is_recording and slot.clip.t0 == top - 1
    slot.clip.notes = []


def test_loop_from_the_top_on_midi_plays_on_cleanly():
    song, fl, slot, top = midi_take()
    start_take(song, fl, slot, top)         # on the beat before the top
    clip = slot.clip
    # tapped along before the top, then kick and hat a little early on it
    clip.notes = [Note(0.4, .1, SNARE), Note(0.95, .1, KICK, 90), Note(0.9, .1, HAT)]
    for _ in range(30):
        song.current_song_time = max(top, song.current_song_time) + 0.02; tick(fl)
    # on the start while it still records, so Live plays them as it closes
    assert notes_of(clip) == [(0.4, SNARE, 100), (1.0, KICK, 90), (1.0, HAT, 100)]
    assert clip.loop_start == 0             # not yet: Live would lengthen a held note
    song.current_song_time = top + 4
    press(fl, song, 16)                     # closes on the end of the loop, top + 16
    assert fl._take['stop_at'] == top + 16 and 'line' not in fl._take
    clip.notes.append(Note(16.96, .1, KICK, 120))
    song.current_song_time = top + 15.9; tick(fl)
    assert clip.is_recording and clip.loop_start == clip.start_marker == 1.0
    song.current_song_time = top + 16
    slot.clip.is_recording = False          # Live ends it on its line
    assert clip.playing_position == 1.0     # on the loop's start, not before the top
    settle(fl, song)
    assert (clip.loop_start, clip.loop_end, clip.start_marker) == (1.0, 17.0, 1.0)
    assert notes_of(clip) == [(1.0, KICK, 120), (1.0, HAT, 100)]
    assert in_step(clip, song, top, 16.0) and not any('moved' in m for m in fl.logs)


def late_close(notes, late=0.0):
    song, fl, slot, top = midi_take()
    start_take(song, fl, slot, top)
    slot.clip.notes = notes
    for _ in range(20):
        song.current_song_time = max(top, song.current_song_time) + 0.02; tick(fl)
    song.current_song_time = top + 16 + late
    press(fl, song, 16)
    return song, fl, slot, top


def test_a_late_close_on_midi_plays_on_in_step():
    song, fl, slot, top = late_close([Note(1.0, .1, KICK), Note(5.0, .1, SNARE), Note(17.3, .1, SNARE)])
    clip = slot.clip
    # Live needs 0.25 s (0.5 beats) to take up the loop start: the next line after that
    assert fl._take['line'] == top + 16.5
    tick(fl)
    assert clip.loop_start == 1.5
    song.current_song_time = top + 16.27; tick(fl)
    assert slot.quantized[-1] == ('q_sixtenth', top + 16.5)
    song.current_song_time = top + 16.5
    clip.is_recording = False
    assert in_place(clip, song, top - 1, 16.0)
    settle(fl, song)
    # the loop's start stays on the clip's grid, however late the close
    assert (clip.loop_start, clip.loop_end) == (1.0, 17.0)
    assert notes_of(clip) == [(1.0, KICK, 100), (5.0, SNARE, 100)]
    assert in_place(clip, song, top - 1, 16.0) and not any('moved' in m for m in fl.logs)
    # the start marker follows once nothing is about to play
    song.current_song_time = top + 17; tick(fl, 45)
    assert (clip.start_marker, fl._markers) == (1.0, [])
    assert in_place(clip, song, top - 1, 16.0)


def test_the_start_marker_of_a_busy_loop_waits_until_it_stops():
    song, fl, slot, top = late_close([Note(1 + i * .5, .1, HAT) for i in range(32)])
    settle(fl, song)
    clip = slot.clip
    for _ in range(40):
        song.current_song_time += 0.4; tick(fl, 21)
        assert clip.start_marker == 1.5 and in_place(clip, song, top - 1, 16.0)
    clip.playing = False
    tick(fl)
    assert (clip.start_marker, fl._markers) == (1.0, [])


def test_a_press_close_to_the_top_takes_a_nearer_line():
    song, fl, first = looping_first()
    keys = midi(song.tracks[2])
    top = top_in(first, song)
    song.current_song_time = top - 0.8      # the line a beat before has passed
    press(fl, song, 16, keys)
    assert fl._take['pre'] == ('q_eight', 0.5, top - 0.5)
    tick(fl)
    song.current_song_time = top - 0.5; tick(fl)
    assert keys.clip_slots[0].clip.t0 == top - 0.5
    song, fl, first = looping_first()
    keys = midi(song.tracks[2])
    top = top_in(first, song)
    song.current_song_time = top - 0.1      # too close for any: FirstLoop starts it
    press(fl, song, 16, keys)
    tick(fl)
    assert fl._take['pre'] is None and keys.clip_slots[0].clip.is_recording


def test_cancelling_in_the_beat_before_the_top():
    song, fl, slot, top = midi_take()
    song.current_song_time = top - 1.5; tick(fl)
    assert press(fl, song, 16) == 'FirstLoop: cancelled - it had not started yet'
    song.current_song_time = top + 1; tick(fl)
    assert not slot.has_clip and fl._take is None
    song, fl, slot, top = midi_take()
    start_take(song, fl, slot, top)
    song.current_song_time = top - 0.3; tick(fl)
    assert press(fl, song, 16) == 'FirstLoop: cancelled'


def test_a_long_note_does_not_last_past_the_take():
    song, fl, slot, top = midi_take()
    start_take(song, fl, slot, top)
    clip = slot.clip
    clip.notes = [Note(15.0, 3.0, KICK), Note(3.0, 8.0, HAT)]   # lengthened by Live as the loop start moved
    for _ in range(20):
        song.current_song_time = max(top, song.current_song_time) + 0.02; tick(fl)
    song.current_song_time = top + 4
    press(fl, song, 16)
    settle(fl, song)
    assert sorted((n.start_time, n.duration) for n in clip.notes) == [(3.0, 8.0), (15.0, 2.0)]


def test_deleting_the_track_while_it_records_is_no_error():
    song, fl, slot, top = midi_take()
    start_take(song, fl, slot, top)

    class Gone(type(slot)):                 # what a deleted track's slot does in Live
        clip = has_clip = property(lambda self: (_ for _ in ()).throw(RuntimeError('ClipSlot')))
    slot.__class__ = Gone
    song.tracks.pop(2)
    song.current_song_time = top + 2
    tick(fl, 3)
    fl.run_polls()
    assert fl._take is None and 'was deleted' in fl.msgs[-1]
    assert not any('error' in m for m in fl.msgs)


def test_seam_can_be_turned_off():
    song, fl, first = looping_first()
    write_settings({'seam_ms': 0})
    fl.run_polls()
    keys = midi(song.tracks[2])
    press(fl, song, 14, keys)
    start = song.current_song_time
    song.current_song_time = start + 14
    press(fl, song, 16)
    assert fl._take['stop_at'] == fl._take['end_at']
    slot = keys.clip_slots[0]
    slot.clip.notes = [Note(15.95, .1, KICK)]
    settle(fl, song)
    assert notes_of(slot.clip) == [(15.95, KICK, 100)]


def test_cancelling_a_blinking_wait_cancels_live_s_launch():
    song, fl, first = looping_first()
    keys = song.tracks[2]
    song.current_song_time += 13            # 3 beats before the top: a line on it
    press(fl, song, 16, keys)
    slot = keys.clip_slots[0]
    assert slot.is_triggered
    assert press(fl, song, 16) == 'FirstLoop: cancelled - it had not started yet'
    assert not slot.is_triggered and keys.stopped
    song.current_song_time += 10
    assert not slot.has_clip and fl._take is None


def test_redo_while_blinking_starts_over_waiting():
    song, fl, first = looping_first()
    keys = song.tracks[2]
    song.current_song_time += 13
    press(fl, song, 16, keys)
    slot = keys.clip_slots[0]
    assert slot.is_triggered
    press(fl, song, 15)
    assert slot.is_triggered and 'start_at' in fl._take and not slot.has_clip


def test_if_live_does_not_end_on_the_line_firstloop_does():
    song, fl, first = looping_first()
    keys = song.tracks[2]
    song.current_song_time += 13
    top = top_in(first, song)
    press(fl, song, 16, keys)
    song.current_song_time = top; tick(fl)  # Live starts it on the top
    song.current_song_time = top + 13
    press(fl, song, 16)
    slot = keys.clip_slots[0]
    assert fl._take['live_stops']
    slot.pending = None                     # Live dropped it
    song.current_song_time = top + 16; tick(fl)
    fired = []
    fire = slot.fire
    slot.fire = lambda: (fired.append(song.current_song_time), fire())
    tick(fl, 25)
    assert fired and 'did not end' in ' '.join(fl.logs)


def test_seam_setting_is_checked():
    cfg, problems = S.check({'seam_ms': 400})
    assert cfg['seam_ms'] == 80 and problems
    cfg, problems = S.check({'seam_ms': 120})
    assert cfg['seam_ms'] == 120 and not problems


def test_tempo_knob_and_reset_work_while_the_tempo_is_held():
    song, fl, first = looping_first()
    song.record_mode = True
    tempo_lane(song, fl, 125.0)
    press(fl, song, 14, song.tracks[2]); tick(fl)
    turn(fl, 'A1', 64, 66)                  # +2 steps of 0.5 BPM
    tick(fl, 3)
    assert abs(song.tempo - 121.0) < 1e-6
    press(fl, song, 12, bank='B')           # tempo back to the first loop
    tick(fl, 3)
    assert abs(song.tempo - 120.0) < 1e-6


def test_first_loop_tempo_survives_the_tempo_lane_after_bar_1_moves():
    song, fl = setup()
    song.record_mode = True
    tempo_lane(song, fl, 125.0)
    drums = song.tracks[0]
    press(fl, song, 16, drums); tick(fl)
    play(song, 7.3); press(fl, song, 16); settle(fl, song)
    assert abs(song.tempo - fl._first_info['tempo']) < 0.01 and abs(song.tempo - 125.0) > 1.0


def test_held_tempo_lets_go():
    song, fl, first = looping_first()
    song.record_mode = True
    press(fl, song, 14, song.tracks[2])
    assert fl._held_tempo is not None
    fl._held_tempo = (fl._held_tempo[0], 0.0)   # its time is up
    tick(fl)
    song.tempo = 90.0                       # set by hand in Live afterwards
    tick(fl, 3)
    assert fl._held_tempo is None and song.tempo == 90.0


def test_without_arrangement_record_the_jump_leaves_it_alone():
    song, fl = setup()
    song.record_mode = False
    drums = song.tracks[0]
    press(fl, song, 16, drums); play(song, 7.3); press(fl, song, 16)
    assert song.record_mode is False


def layer_of_two(tempo=125.0):
    """The first loop (16 beats) and a layer on the keys two loops long,
    recorded from the top; the layer's slot and that top."""
    song, fl, first = looping_first(tempo)
    keys = song.tracks[2]
    play(song, 1.5)
    top = top_in(first, song)
    press(fl, song, 16, keys)
    song.current_song_time = top; tick(fl)
    song.current_song_time = top + 20; press(fl, song, 16)
    settle(fl, song)
    tick(fl)
    slot = keys.clip_slots[0]
    assert (slot.clip.loop_start, slot.clip.loop_end) == (0.0, 32.0)
    return song, fl, slot, top


def as_recorded(clip, song, anchor, length):
    # plays where it was recorded: its loop start on the anchor, whole loops on
    want = clip.loop_start + (song.current_song_time - anchor) % length
    return abs((clip.playing_position - want + length / 2) % length - length / 2) < 1e-6


def test_a_loop_launched_again_starts_in_step():
    song, fl, slot, top = layer_of_two()
    clip = slot.clip
    assert as_recorded(clip, song, top, 32.0)
    slot.stop(); tick(fl)                   # stripped back...
    song.current_song_time = top + 78.5; tick(fl)
    slot.fire(); tick(fl)                   # ...and back in, on the bar at top + 80
    assert slot.is_triggered and clip.start_marker == 16.0   # its second half, not its start
    song.current_song_time = top + 80.5; tick(fl)
    assert clip.is_playing and as_recorded(clip, song, top, 32.0)
    assert not any('moved a relaunched' in m for m in fl.logs)    # started there: no jump
    assert any('starts again at clip beat 16.000' in m for m in fl.logs)


def test_after_the_transport_stops_the_first_loop_launched_leads():
    song, fl, slot, top = layer_of_two()
    first = song.tracks[0].clip_slots[0]
    slot.stop(); first.stop()
    song.is_playing = False; tick(fl)
    song.current_song_time = 0.0; song.is_playing = True; tick(fl)     # Live plays from the start again
    slot.fire(); tick(fl)                   # the layer first: from its start, on the bar at 4
    assert slot.clip.start_marker == 0.0
    song.current_song_time = 23.5; tick(fl)
    assert as_recorded(slot.clip, song, 4.0, 32.0)
    first.fire(); tick(fl)                  # the first loop joins it on the bar at 24
    song.current_song_time = 24.5; tick(fl)
    layer = slot.clip.playing_position      # 20.5: the layer's second time round the first loop
    assert abs(first.clip.playing_position - layer % 16.0) < 1e-6
    assert as_recorded(slot.clip, song, 4.0, 32.0)


def test_an_unquantized_launch_is_moved_into_step():
    song, fl, slot, top = layer_of_two()
    slot.stop(); tick(fl)
    song.current_song_time = top + 69.25; tick(fl)
    song.clip_trigger_quantization = 'q_no_q'
    slot.fire(); tick(fl)                   # Live starts it at once, from its start marker
    assert as_recorded(slot.clip, song, top, 32.0)
    assert any('moved a relaunched loop' in m for m in fl.logs)


def test_relaunch_in_step_can_be_turned_off():
    song, fl, slot, top = layer_of_two()
    fl._cfg['relaunch_in_step'] = False
    slot.stop(); tick(fl)
    song.current_song_time = top + 78.5; tick(fl)
    slot.fire(); tick(fl)
    song.current_song_time = top + 80.5; tick(fl)
    assert slot.clip.start_marker == 0.0 and not as_recorded(slot.clip, song, top, 32.0)


def test_a_deleted_loop_is_forgotten():
    song, fl, slot, top = layer_of_two()
    assert len(fl._phases) == 2             # the first loop and the layer
    slot.delete_clip(); tick(fl)
    assert [e['slot'] for e in fl._phases] == [song.tracks[0].clip_slots[0]]


def test_redo_deletes_a_take_while_it_records():
    # so Arrangement Record keeps it, as when deleting it by hand
    song, fl = setup()
    drums = song.tracks[0]
    press(fl, song, 16, drums); play(song, 3)
    slot = fl._take['slot']
    first = slot.clip
    stopped = []
    slot.stop = lambda: stopped.append(1)
    press(fl, song, 15)
    assert all(s.clip is not first for s in drums.clip_slots) and not stopped and fl._take is not None


def test_cancel_and_redo():
    song, fl = setup()
    keys = song.tracks[2]
    press(fl, song, 16, song.tracks[0]); play(song, 8); press(fl, song, 16); settle(fl, song)
    assert press(fl, song, 14, keys).endswith('(ends on a bar)')
    assert press(fl, song, 16) == 'FirstLoop: cancelled'
    settle(fl, song)
    assert not any(s.has_clip for s in keys.clip_slots)
    press(fl, song, 14, keys)
    first = fl._take['slot'].clip
    play(song, 2)
    press(fl, song, 15)                     # redo while recording
    settle(fl, song)
    # the take is gone; the new one may record in the same, now empty, slot
    assert all(s.clip is not first for s in keys.clip_slots)
    assert fl._take is not None and fl._take['slot'].clip is not first and len(song.tracks) == 3


def test_deleting_the_first_loop_lets_any_track_set_the_tempo():
    song, fl = setup()
    drums, _, keys = song.tracks
    press(fl, song, 16, drums); play(song, 8); press(fl, song, 16); settle(fl, song)
    slot, clip = fl._first
    slot.clip = Clip()                      # a different clip in the same slot
    assert not fl._first_exists()
    slot.clip = clip
    assert fl._first_exists()
    drums.clip_slots[0].clip = None         # deleted by hand
    assert 'first loop' in press(fl, song, 16, keys)
    play(song, 7); press(fl, song, 16); settle(fl, song)
    assert abs(song.tempo - 4 * 4 * 60 / 7.0) < 1e-6


def test_layer_gets_a_new_track():
    song, fl = setup()
    drums, mic, _ = song.tracks
    press(fl, song, 16, drums); play(song, 8); press(fl, song, 16); settle(fl, song)
    press(fl, song, 14, mic); play(song, 4); press(fl, song, 16); settle(fl, song)
    assert len(song.tracks) == 3            # mic wasn't playing yet: no copy
    press(fl, song, 14, mic)
    copy_track = song.tracks[2]
    assert len(song.tracks) == 4 and song.view.selected_track is copy_track
    assert not mic.arm and copy_track.arrangement_clips == []
    assert sum(1 for s in copy_track.clip_slots if s.has_clip) == 1   # only the new take
    play(song, 4); press(fl, song, 16); settle(fl, song)
    press(fl, song, 15); play(song, 4); press(fl, song, 16); settle(fl, song)
    assert len(song.tracks) == 4            # redo stays on the copy


def test_sections_keep_their_pads():
    song, fl = setup()
    assert 'no section 3 yet' in press(fl, song, 3)
    press(fl, song, 13); press(fl, song, 13)
    s1, s2 = fl._sections[:2]
    assert (s1.name, s2.name) == ('Section 1', 'Section 2')
    press(fl, song, 2)
    assert s2.fired == 1
    song.scenes.remove(s1)
    assert 'no section 1 yet' in press(fl, song, 1)
    press(fl, song, 2)
    assert s2.fired == 2
    press(fl, song, 13)
    assert fl._sections[0].name == 'Section 1' and fl._sections[1] is s2


def test_banks_a_and_b_are_used_and_c_is_free():
    setup()
    bank_a = [36 + i for i in range(8)] + [48, 49, 50, 51]
    bank_b = [35 + 16 + p for p in (9, 10, 11, 12, 13, 14, 15, 16)]
    assert sorted(BE.REG) == sorted(bank_a + bank_b)    # notes 68-83 (bank C) reach the tracks
    assert sorted(EE.KNOBS) == sorted(S.DEFAULTS['knob_ccs'])


# --------------------------------------------------- settings, status, names --
def test_settings_check_falls_back_per_value():
    cfg, problems = S.check({})
    assert cfg == S.DEFAULTS and problems == []
    cfg, problems = S.check({'bars': 8, 'bpm_min': 'fast', 'align_grid': 1, 'channel': 17,
                             'colour': 'red', 'pads': {'16': 'loop', '17': 'redo', '2': 'dance', 'b3': 'mute'}})
    assert cfg['bars'] == 8 and cfg['bpm_min'] == 80.0 and cfg['align_grid'] is True
    assert cfg['channel'] == 10 and cfg['pads'] == {'A16': 'loop', 'B3': 'mute'}   # old files: bank A
    assert len(problems) == 6
    cfg, problems = S.check({'bpm_min': 150, 'bpm_max': 100})
    assert (cfg['bpm_min'], cfg['bpm_max']) == (80.0, 160.0) and problems
    assert S.section_pads({'B1': 'section', 'A1': 'loop', 'A9': 'section', 'A3': 'section'}) == ['A3', 'A9', 'B1']
    cfg, problems = S.check({'knobs': {'A1': 'pitch', 'D1': 'tempo', 'B7': 'tempo', 'C2': 'pan'},
                             'knob_mode': 'steps', 'knob_ccs': [1, 2]})
    assert cfg['knobs'] == {'A1': 'pitch'} and cfg['knob_mode'] == 'absolute'
    assert cfg['knob_ccs'] == S.DEFAULTS['knob_ccs'] and len(problems) == 5


def test_settings_save_keeps_only_changes():
    setup()
    cfg = dict(S.DEFAULTS, bars=2)
    S.save(cfg)
    with open(S.SETTINGS_PATH) as f:
        assert json.load(f) == {'bars': 2}
    assert S.load() == (cfg, [])


def test_custom_pad_layout():
    pads = {'4': 'loop', '3': 'redo', '1': 'save_section', '9': 'section', '10': 'section'}
    song, fl = setup(settings={'pads': pads})
    assert fl.msgs[0] == 'FirstLoop: ready (A4 loop, A3 redo, A1 save section, A9-10 sections, left pedal loop now, middle pedal loop)'
    assert sorted(BE.REG) == sorted(35 + p for p in (1, 3, 4, 9, 10))
    assert 'no section 1 yet - pad A1 saves' in press(fl, song, 9)
    assert 'section 1 (pad A9)' in press(fl, song, 1)
    press(fl, song, 4, song.tracks[0]); play(song, 8); press(fl, song, 4); settle(fl, song)
    assert abs(song.tempo - 120.0) < 1e-6


def test_bad_settings_file_is_reported_and_defaults_used():
    song, fl = setup(settings={'bars': 0})
    assert 'bars must be between' in fl.msgs[-1]
    assert fl._cfg['bars'] == 4


def test_settings_reload_while_live_runs():
    song, fl = setup()
    write_settings({'bars': 8, 'bpm_min': 60.0, 'bpm_max': 200.0})
    fl.run_polls()
    assert fl.msgs[-1] == 'FirstLoop: settings updated'
    assert fl._fit(16.0) == (8, 120.0)      # 8 bars now, not 4
    assert fl._fit(8.0) == (4, 120.0)       # 240 BPM is over 200: halved
    write_settings({'pads': {'1': 'loop'}})
    fl.run_polls()
    assert 'restart Live' in fl.msgs[-1]
    assert fl._cfg['pads'] == S.DEFAULTS['pads'] and fl._cfg['bars'] == 4
    st = status(fl)
    assert st['restart_needed'] and st['pads'] == S.DEFAULTS['pads']


def test_status_file_follows_what_happens():
    song, fl = setup()
    drums = song.tracks[0]
    st = status(fl)
    assert st['running'] and st['state'] == 'idle' and st['first_loop'] is None
    assert st['selected_track'] == 'Drums - Organic' and st['tempo'] == 125.0
    assert [x['pad'] for x in st['sections']] == ['A%d' % n for n in range(1, 9)]
    press(fl, song, 16, drums)
    assert status(fl)['state'] == 'recording_first'
    play(song, 8); press(fl, song, 16)
    assert status(fl)['state'] == 'fitting'
    settle(fl, song)
    st = status(fl)
    assert st['state'] == 'idle' and st['tempo'] == 120.0
    assert st['first_loop'] == {'track': 'Drums - Organic', 'bars': 4, 'tempo': 120.0}
    press(fl, song, 13)
    st = status(fl)
    assert st['sections'][0] == {'pad': 'A1', 'name': 'Section 1'} and st['sections'][1]['name'] is None
    assert st['message'].startswith('saved what is playing')
    drums.clip_slots[0].clip = None
    assert status(fl)['first_loop'] is None
    fl.disconnect()
    assert status(fl)['running'] is False


def test_presses_reach_the_status_at_once():
    song, fl = setup()
    assert status(fl)['press'] is None
    BE.REG[35 + 11 + 16].l(100)             # pad 11 on bank B: metronome
    BE.REG[35 + 11 + 16].l(0)               # releasing it is not a press
    with open(S.STATUS_PATH) as f:          # written by the press, before any poll
        st = json.load(f)
    assert st['press'] == {'pad': 11, 'bank': 'B', 'count': 1}
    assert st['message'] == 'metronome on' and st['metronome'] is True
    press(fl, song, 16, song.tracks[0])
    st = status(fl)
    assert st['press'] == {'pad': 16, 'bank': 'A', 'count': 2} and st['state'] == 'recording_first'


def test_panel_opens_once_when_live_starts():
    song, fl = setup()
    for _ in range(FL.PANEL_DELAY_POLLS - 1):
        fl.run_polls()
    assert LAUNCHES == []
    for _ in range(20):
        fl.run_polls()
    assert LAUNCHES == [os.getpid()]          # Live's process, so it closes with Live


def test_panel_can_be_left_closed():
    song, fl = setup(settings={'open_panel_with_live': False})
    for _ in range(20):
        fl.run_polls()
    assert LAUNCHES == []


def test_panel_that_cannot_start_is_reported():
    song, fl = setup()

    def fail(pid):
        raise OSError('no pythonw.exe or python.exe on PATH')
    FL._launch_panel = fail
    for _ in range(FL.PANEL_DELAY_POLLS):
        fl.run_polls()
    assert 'could not open the panel' in fl.msgs[-1]
    assert status(fl)['running']                # the poll goes on


def test_names_in_live():
    song, fl = setup()
    drums, mic, _ = song.tracks
    press(fl, song, 16, drums); play(song, 8); press(fl, song, 16); settle(fl, song)
    clip = drums.clip_slots[0].clip
    assert clip.name == '>> first loop (4 bars)' and clip.color == FL.FIRST_LOOP_COLOR
    for _ in range(2):
        press(fl, song, 14, mic); play(song, 4); press(fl, song, 16); settle(fl, song)
        mic = song.view.selected_track
    assert [t.name for t in song.tracks] == ['Drums - Organic', 'Mic - Clean', 'Mic - Clean 2', 'S61 - Keys']
    press(fl, song, 14, mic)                # a layer on the layer
    assert song.view.selected_track.name == 'Mic - Clean 3'


def test_names_in_live_can_be_turned_off():
    song, fl = setup(settings={'name_in_live': False})
    drums = song.tracks[0]
    press(fl, song, 16, drums); play(song, 8); press(fl, song, 16); settle(fl, song)
    assert not hasattr(drums.clip_slots[0].clip, 'name')
    press(fl, song, 16, drums)
    assert song.view.selected_track.name == 'Drums - Organic'


def test_layer_names():
    assert FL._layer_name('Mic', ['Drums']) == 'Mic 2'
    assert FL._layer_name('Mic 2', ['Mic', 'Drums']) == 'Mic 3'
    assert FL._layer_name('Mic', ['Mic 2', 'Mic 5']) == 'Mic 6'
    assert FL._layer_name('Synth 80', ['Drums']) == 'Synth 80 2'
    assert FL._keys_text(['A1', 'A2', 'A3', 'A5', 'A9', 'A10', 'B1']) == 'A1-3, A5, A9-10, B1'


# ------------------------------------------------------- helpers and knobs --
def first_loop(fl, song):
    press(fl, song, 16, song.tracks[0]); play(song, 8); press(fl, song, 16); settle(fl, song)
    song.tempo = round(song.tempo, 6)        # 120.0, not 119.99999999


def test_helper_pads():
    song, fl = setup()
    drums, mic, keys = song.tracks
    press(fl, song, 16, mic)                # recording: no undo or stopping in the middle
    assert 'finish (or redo) the loop first' in press(fl, song, 16, bank='B')
    assert 'finish (or redo)' in press(fl, song, 9, bank='B')
    assert 'sets the tempo when it closes' in press(fl, song, 12, bank='B')
    play(song, 8); press(fl, song, 16); settle(fl, song)
    assert press(fl, song, 16, bank='B') == 'FirstLoop: undo' and song.undone == 1
    song.can_undo = False
    assert 'nothing to undo' in press(fl, song, 16, bank='B')
    assert press(fl, song, 15, bank='B') == 'FirstLoop: muted "Mic - Clean"' and mic.mute
    press(fl, song, 15, bank='B')
    assert not mic.mute
    assert press(fl, song, 14, bank='B') == 'FirstLoop: selected "S61 - Keys"'
    press(fl, song, 14, bank='B')
    assert song.view.selected_track is keys        # stays on the last track
    press(fl, song, 13, bank='B'); press(fl, song, 13, bank='B'); press(fl, song, 13, bank='B')
    assert song.view.selected_track is drums
    song.view.selected_track = song.master_track
    assert 'no mute' in press(fl, song, 15, bank='B')
    press(fl, song, 13, bank='B')
    assert song.view.selected_track is keys        # from the master: the last track
    press(fl, song, 9, bank='B')
    assert song.stopped == 1
    press(fl, song, 11, bank='B')
    assert song.metronome
    song.tempo = 133.0
    assert press(fl, song, 12, bank='B') == 'FirstLoop: tempo back to 120.00 BPM' and song.tempo == 120.0


def test_tempo_reset_needs_a_first_loop():
    song, fl = setup()
    assert 'no first loop' in press(fl, song, 12, bank='B')


# ------------------------------------------------------------- tempo undo --
def undo_tempo(fl, song):
    said = len(fl.msgs)
    press(fl, song, 10, bank='B')
    for _ in range(100):                    # it may wait for a line, then checks
        play(song, 0.02 if song.is_playing else 0); tick(fl)
    assert not fl._undoing and fl._refitted == []
    return fl.msgs[said]


def with_first(clip, first, length):
    # a loop recorded from the first loop's top is where the first loop is
    off = (clip.playing_position - clip.loop_start) - (first.playing_position - first.loop_start)
    return abs((off + length / 2) % length - length / 2) < 1e-6


def on_a_bar(clip, song):
    top = song.current_song_time - (clip.playing_position - clip.loop_start)
    return abs((top + 2) % 4 - 2) < 1e-6


def test_tempo_undo_on_a_sequenced_sound():
    # a real take (28 Dec 2026): held notes over a sequenced sound at 125 BPM,
    # 11.64 s long, came out as 4 bars at 82.5, the sequence at 2/3 speed
    starts = [0.0, 2.9992, 6.0227, 9.0642, 12.0758, 15.0871, 18.1409, 21.1643, 22.7123]
    song, fl = setup(tempo=125.0)
    keys = song.tracks[2]
    press(fl, song, 16, keys)
    clip = keys.clip_slots[0].clip
    song.current_song_time += 24.24187453
    clip.notes = [Note(t, 1.5, 60 + i) for i, t in enumerate(starts)]
    press(fl, song, 16); settle(fl, song)
    assert abs(song.tempo - 82.5) < 0.01 and clip.loop_end == 16.0
    fitted = [(n.start_time, n.duration) for n in clip.notes]
    assert status(fl)['tempo_undo'] == {'tempo': 125.0, 'bars': 6}
    play(song, 2.0)
    msg = undo_tempo(fl, song)
    assert msg == ('FirstLoop: tempo 125.00 BPM, the first loop is 6 bars now, 1.0% faster than you played it'
                   ' - press again for 82.50')
    assert song.tempo == 125.0
    assert (clip.loop_start, clip.loop_end, clip.end_marker) == (0.0, 24.0, 24.0)
    # every note is within 1% of where it was played, nearer the beat
    for n, t in zip(clip.notes, starts):
        assert abs(n.start_time - t * 24.0 / 24.24187453) < 1e-3
    assert max(abs(n.start_time - round(n.start_time)) for n in clip.notes[:8]) < 0.07
    assert on_a_bar(clip, song)
    st = status(fl)
    assert (st['first_loop']['bars'], st['first_loop']['tempo']) == (6, 125.0)
    assert st['tempo_undo'] == {'tempo': 82.5, 'bars': 4}
    assert clip.name == '>> first loop (6 bars)'
    song.tempo = 90.0                       # the tempo reset pad goes to the tempo it has now
    assert 'back to 125.00' in press(fl, song, 12, bank='B')
    # and back again, as it was
    msg = undo_tempo(fl, song)
    assert '4 bars now - press again for 125.00' in msg
    assert abs(song.tempo - 82.5) < 0.01 and clip.loop_end == 16.0 and on_a_bar(clip, song)
    for n, (t, d) in zip(clip.notes, fitted):
        assert abs(n.start_time - t) < 1e-6 and abs(n.duration - d) < 1e-6


def test_tempo_undo_keeps_the_layers_in_step():
    # 8 s at 180 BPM: 4 bars at 120, or 6 at 180
    for at in (0.3, 3.1, 7.7, 12.9):
        song, fl, slot, top = layer_of_two(180.0)
        first, clip = song.tracks[0].clip_slots[0].clip, slot.clip
        clip.notes = [Note(0, .5), Note(20, .5)]
        copied = song.tracks[2].clip_slots[1]   # a section's copy of the layer, not playing
        copied.clip = copy.copy(clip); copied.clip.playing = False
        play(song, at)
        before, was = first.playing_position * 1.5, song.current_song_time
        undo_tempo(fl, song)
        assert abs(song.tempo - 180.0) < 1e-6
        assert (first.loop_end, clip.loop_start, clip.loop_end, copied.clip.loop_end) == (24.0, 0.0, 48.0, 48.0)
        assert [n.start_time for n in clip.notes] == [n.start_time for n in copied.clip.notes] == [0.0, 30.0]
        assert on_a_bar(first, song) and with_first(clip, first, 24.0)
        moved = first.playing_position - before - (song.current_song_time - was)
        assert abs((moved + 12) % 24 - 12) <= 3.0   # half a bar at most, and up to a beat before the line
        assert song.clip_trigger_quantization == 'q_bar'
        assert not any('refitted loop' in m for m in fl.logs)       # right at once
        # stopped and launched again, it still starts in step
        slot.stop(); tick(fl)
        song.current_song_time += 60.3; tick(fl)
        slot.fire(); tick(fl)
        song.current_song_time += 4.0; tick(fl)
        assert clip.is_playing and with_first(clip, first, 24.0)


def test_tempo_undo_fits_a_loop_that_starts_inside_its_clip():
    # a MIDI layer has a beat before its top; its start marker moves as it plays
    song, fl, first = looping_first(180.0)
    keys = midi(song.tracks[2])
    play(song, 1.5)
    top = top_in(first, song)
    press(fl, song, 16, keys)
    song.current_song_time = top - 1.5; tick(fl)
    song.current_song_time = top - 1; tick(fl)
    clip = keys.clip_slots[0].clip
    clip.notes = [Note(5.0, .5)]
    song.current_song_time = top + 4; tick(fl)
    press(fl, song, 16); settle(fl, song)
    assert (clip.loop_start, clip.loop_end, clip.start_marker) == (1.0, 17.0, 1.0)
    play(song, 2.2)
    for want in ((1.5, 25.5, 7.5), (1.0, 17.0, 5.0)):
        undo_tempo(fl, song)
        got = (clip.loop_start, clip.loop_end, clip.notes[0].start_time)
        assert max(abs(a - b) for a, b in zip(got, want)) < 1e-6
        assert with_first(clip, first, first.loop_end) and on_a_bar(first, song)
    assert not any('refitted loop' in m for m in fl.logs)
    # Live launched it from where it was; its start marker goes back once it
    # stops, not while it plays, however quiet it is
    marker = clip.start_marker
    song.current_song_time += 1.0; tick(fl, 200)
    assert clip.start_marker == marker != 1.0 and with_first(clip, first, first.loop_end)
    keys.clip_slots[0].stop(); tick(fl)
    assert abs(clip.start_marker - 1.0) < 1e-6


def test_tempo_undo_waits_for_a_line_far_enough_ahead():
    # Live plays the old start if the line is closer than about 0.1 s
    song, fl, first = looping_first(180.0)
    slot = song.tracks[0].clip_slots[0]
    for before, waits in ((0.2, True), (0.4, False), (2.1, True), (3.99, False)):
        song.current_song_time = math.ceil(song.current_song_time / 4 + 1) * 4 - before
        tempo, quantized = song.tempo, len(slot.quantized)
        press(fl, song, 10, bank='B')
        assert (fl._undoing, song.tempo == tempo, slot.is_triggered) == (waits, waits, not waits)
        for _ in range(12):
            play(song, 0.01); tick(fl)
        assert len(slot.quantized) == quantized + 1 and song.tempo != tempo
        assert song.clip_trigger_quantization == 'q_bar'
        for _ in range(100):
            play(song, 0.02); tick(fl)
        assert on_a_bar(first, song) and not any('refitted loop' in m for m in fl.logs)


def test_a_section_saved_after_a_tempo_undo_starts_from_the_loops_start():
    song, fl, first = looping_first(180.0)
    first.notes = [Note(i, 1.0) for i in range(16)]     # never quiet
    drums = song.tracks[0]
    play(song, 2.0)
    undo_tempo(fl, song)
    assert first.start_marker != 0.0
    capture = song.capture_and_insert_scene

    def with_clips():                       # Live copies what plays into the new scene
        capture()
        slot = drums.clip_slots[song.scenes.index(song.view.selected_scene)]
        slot.clip = copy.copy(first)
    song.capture_and_insert_scene = with_clips
    press(fl, song, 13)
    section = drums.clip_slots[1]
    assert section.clip.start_marker != 0.0
    section.stop(); tick(fl)
    assert section.clip.start_marker == 0.0


def test_tempo_undo_keeps_audio_at_its_speed():
    for kw in ({}, {'end_marker': True}):
        song, fl, clip = record_audio(180.0, **kw)
        layer = AudioClip(120.0, **kw)      # a layer, as Live leaves it: no marker at its end
        layer.is_recording, layer.loop_end, layer.end_marker, layer.looping = False, 16.0, 16.0, True
        layer.song, layer.launched = song, (song.current_song_time, 0.0)
        song.tracks[2].clip_slots[0].clip = layer
        for beats, spb in ((24.0, 60 / 180.0), (16.0, 0.5), (24.0, 60 / 180.0)):
            undo_tempo(fl, song)
            for c in (clip, layer):
                assert c.loop_end == beats
                for beat, within in ((1.0, 1e-6), (beats - 0.1, 1e-6), (beats, 0.01)):
                    assert abs(c.seconds_at(beat) - beat * spb) < within, (kw, beats, beat, c.markers())


def test_tempo_undo_leaves_older_clips_alone():
    song, fl = setup(tempo=180.0)
    old = Clip()
    old.is_recording, old.loop_end, old.end_marker, old.looping = False, 8.0, 8.0, True
    old.song, old.launched, old.notes = song, (100.0, 0.0), [Note(3, .5)]
    song.tracks[1].clip_slots[2].clip = old
    first_loop(fl, song)
    undo_tempo(fl, song)
    assert song.tempo == 180.0 and song.tracks[0].clip_slots[0].clip.loop_end == 24.0
    assert (old.loop_end, old.notes[0].start_time, old.launched) == (8.0, 3, (100.0, 0.0))


def test_tempo_undo_corrects_a_loop_live_moved_late():
    song, fl, slot, top = layer_of_two(180.0)
    first, clip = song.tracks[0].clip_slots[0].clip, slot.clip
    play(song, 0.1)
    press(fl, song, 10, bank='B')
    song.current_song_time = fl._refitted[0]['check'] - 0.1; tick(fl)
    assert clip.playing_position is not None and not slot.is_triggered
    clip.launched = (clip.launched[0], clip.launched[1] - 0.2)
    play(song, 0.2); tick(fl)
    assert with_first(clip, first, 24.0)
    play(song, 0.5); tick(fl)
    assert fl._refitted == []
    assert any('moved a refitted loop 0.200 beats into step' in m for m in fl.logs)


def test_tempo_undo_with_loops_stopped():
    song, fl, slot, top = layer_of_two(180.0)
    first = song.tracks[0].clip_slots[0]
    play(song, 1.1)
    first.stop(); tick(fl)
    undo_tempo(fl, song)                    # the layer says where the loops are
    assert slot.clip.loop_end == 48.0 and first.clip.loop_end == 24.0 and on_a_bar(slot.clip, song)
    song.is_playing = False; tick(fl)
    undo_tempo(fl, song)                    # nothing plays: only refitted
    assert slot.clip.loop_end == 32.0 and first.clip.loop_end == 16.0 and abs(song.tempo - 120.0) < 1e-6


def test_tempo_undo_when_there_is_nothing_to_undo():
    song, fl = setup(tempo=120.0)
    assert 'no first loop' in press(fl, song, 10, bank='B')
    press(fl, song, 16, song.tracks[0])
    assert 'finish (or redo)' in press(fl, song, 10, bank='B')
    play(song, 8); press(fl, song, 16); settle(fl, song)
    assert status(fl)['tempo_undo'] is None
    assert "didn't change the tempo" in press(fl, song, 10, bank='B')
    song.tracks[0].clip_slots[0].clip = None
    assert 'no first loop' in press(fl, song, 10, bank='B')


def test_a_clip_that_cannot_be_refitted_is_reported():
    song, fl, slot, top = layer_of_two(180.0)
    def fail(notes):
        raise RuntimeError('frozen')
    slot.clip.apply_note_modifications = fail
    assert '1 clip could not be fitted' in undo_tempo(fl, song)
    assert song.tracks[0].clip_slots[0].clip.loop_end == 24.0 and abs(song.tempo - 180.0) < 1e-6


def test_knobs_absolute():
    song, fl = setup()
    first_loop(fl, song)
    mic = song.tracks[1]
    song.view.selected_track = mic
    turn(fl, 'A1', 64)                      # the first value only says where the knob is
    assert song.tempo == 120.0
    assert turn(fl, 'A1', 68) == 'FirstLoop: tempo 122.00 BPM'
    turn(fl, 'A1', 60)
    assert song.tempo == 118.0
    turn(fl, 'A2', 100, 90)
    assert abs(mic.mixer_device.volume.value - (0.85 - 10 / 127.0)) < 1e-9
    assert turn(fl, 'A3', 0, 127) == 'FirstLoop: "Mic - Clean" to Reverb 1.00'
    turn(fl, 'A3', 127, 0, 20)              # stays within the range
    assert abs(mic.mixer_device.sends[0].value - 20 / 127.0) < 1e-9
    mic.mixer_device.sends = mic.mixer_device.sends[:1]
    assert 'has no send B' in turn(fl, 'A4', 10, 20)
    assert 'no rack on "Mic - Clean"' in turn(fl, 'A6', 10, 20)
    rack = type('Rack', (), {'can_have_chains': True})()
    rack.parameters = [Param(1, name='Device On'), Param(0.0, 0.0, 127.0, name='Filter')]
    mic.devices = [type('Eq', (), {'parameters': []})(), rack]
    assert turn(fl, 'A6', 30) == 'FirstLoop: "Mic - Clean" Filter 10.00'
    assert 'knob B1 does nothing yet' in turn(fl, 'B1', 0, 5)
    assert not any(l.startswith('FirstLoop: tempo ') for l in fl.logs)   # turning isn't logged


def test_knobs_relative():
    song, fl = setup(settings={'knob_mode': 'relative'})
    first_loop(fl, song)
    turn(fl, 'A1', 1, 1, 3)
    assert song.tempo == 122.5
    turn(fl, 'A1', 127, 126)
    assert song.tempo == 121.0
    turn(fl, 'A1', 0, 64)                   # no movement
    assert song.tempo == 121.0


def test_tempo_knob_waits_for_the_first_loop():
    song, fl = setup()
    press(fl, song, 16, song.tracks[0])
    turn(fl, 'A1', 10, 30)
    assert song.tempo == 125.0 and 'sets the tempo when it closes' in fl.msgs[-1]


def test_pitch_knob():
    song, fl = setup()
    first_loop(fl, song)
    drums, mic, _ = song.tracks
    clip = drums.clip_slots[0].clip         # MIDI: the notes move
    clip.notes = [Note(0, 1, 60), Note(1, 1, 125)]
    turn(fl, 'A5', 0, 2)
    assert [n.pitch for n in clip.notes] == [60, 125] and 'original pitch' in fl.msgs[-1]
    assert turn(fl, 'A5', 3) == 'FirstLoop: "Drums - Organic" loop +1 st'
    turn(fl, 'A5', 12)
    assert [n.pitch for n in clip.notes] == [62, 127]   # the highest note stops at 127
    audio = Clip()
    audio.is_midi_clip, audio.is_recording = False, False
    mic.clip_slots[1].clip = audio
    song.view.selected_track = mic          # the clip playing on the selected track
    assert turn(fl, 'A5', 6) == 'FirstLoop: "Mic - Clean" loop -2 st' and audio.pitch_coarse == -2
    st = status(fl)
    assert st['knob_values']['A5'] == '-2 st' and st['knob_values']['A1'] == '120.00 BPM'
    assert st['knob_values']['A3'] == '0.00' and st['knob_values']['A6'] is None


def test_knob_turns_reach_the_status():
    song, fl = setup()
    turn(fl, 'C6', 3)
    turn(fl, 'C6', 4)
    with open(S.STATUS_PATH) as f:          # written by the turn, before any poll
        st = json.load(f)
    assert st['turn'] == {'knob': 'C6', 'count': 1}
    assert st['knobs'] == S.DEFAULTS['knobs'] and st['knob_channel'] == 1
    assert status(fl)['turn'] == {'knob': 'C6', 'count': 1}   # the first value was no turn


def test_knob_roles_follow_the_settings_file():
    song, fl = setup()
    write_settings({'knobs': {'B1': 'tempo'}})
    fl.run_polls()
    assert not fl._restart_needed
    turn(fl, 'B1', 10, 12)
    assert song.tempo == 126.0
    assert 'does nothing yet' in turn(fl, 'A1', 10, 12)


class FakePedal:
    """Stands in for the Stream Deck Pedal: tests queue presses."""
    def __init__(self):
        self.queue, self.connected, self.closed = [], True, False

    def poll(self):
        out, self.queue = self.queue, []
        return out

    def close(self):
        self.closed = True


def with_pedal(fl):
    timer = fl._pedal_timer
    assert timer.callback == fl._tick and timer.running and timer.interval == FL.PEDAL_TICK_MS
    return fl._pedal, timer


def step_on(pedal, timer, *pedals):
    pedal.queue += list(pedals)
    timer.tick()


def test_pedal_reports():
    import firstloop.pedal as P
    up = (False, False, False)
    assert P.pressed(up, bytes.fromhex('0100030000010000')) == ([2], (False, True, False))
    # held down: not pressed again; let go: nothing
    assert P.pressed((False, True, False), bytes.fromhex('0100030000010000'))[0] == []
    assert P.pressed((False, True, False), bytes.fromhex('0100030000000000')) == ([], up)
    assert P.pressed(up, bytes.fromhex('0100030001000100')) == ([1, 3], (True, False, True))
    assert P.pressed(up, bytes.fromhex('02000300010000')) == ([], up)   # not a pedal report
    assert P.pressed(up, b'\x01\x00') == ([], up)


def test_middle_pedal_records_and_closes_a_loop():
    song, fl = setup(tempo=530.9)
    pedal, timer = with_pedal(fl)
    song.view.selected_track = song.tracks[0]
    step_on(pedal, timer, 2)
    assert fl._take is not None and fl._take['set_tempo']
    play(song, 8.0)
    step_on(pedal, timer, 2)
    settle(fl, song)
    assert abs(song.tempo - 120.0) < 1e-6 and fl._take is None
    with open(S.STATUS_PATH) as f:          # written by the press, before any poll
        st = json.load(f)
    assert st['pedal_press'] == {'pedal': 'P2', 'count': 2}
    assert st['pedals'] == {'P1': 'loop_now', 'P2': 'loop'} and st['pedal_connected'] is True
    step_on(pedal, timer, 3)                # the right one does nothing by default
    assert status(fl)['pedal_press']['count'] == 2


def test_pedal_jobs_follow_the_settings_file():
    song, fl = setup()
    pedal, timer = with_pedal(fl)
    write_settings({'pedals': {'P1': 'metronome', 'P3': 'redo'}})
    fl.run_polls()
    assert not fl._restart_needed
    step_on(pedal, timer, 1)
    assert song.metronome is True and fl.msgs[-1] == 'FirstLoop: metronome on'
    step_on(pedal, timer, 2)                # no longer the loop
    assert fl._take is None
    fl.disconnect()
    assert pedal.closed and not timer.running


def test_pedal_settings_are_checked():
    cfg, problems = S.check({'pedals': {'p1': 'undo', 'P4': 'loop', 'P2': 'section', 'P3': 'fly'}})
    assert cfg['pedals'] == {'P1': 'undo'}
    assert len(problems) == 3
    cfg, problems = S.check({'pedals': 'loop'})
    assert cfg['pedals'] == S.DEFAULTS['pedals'] and problems


if __name__ == '__main__':
    tests = [f for name, f in sorted(globals().items()) if name.startswith('test_')]
    for t in tests:
        t()
        print('ok  ', t.__name__)
    print('%d tests passed' % len(tests))
