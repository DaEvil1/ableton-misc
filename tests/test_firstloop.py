"""Tests for firstloop/ against a small simulated Live (tests/mock).

Run from the repo root with any Python 3:
    python tests/test_firstloop.py

The mock's schedule_message calls callbacks the way Live does (no argument
when the parameter is None); the first real-Live bug came from not doing so.
"""
import copy
import json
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
    def __init__(self, t, d, pitch=60):
        self.start_time, self.duration, self.pitch = t, d, pitch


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

    def get_notes_extended(self, *a):
        return list(self.notes)

    def apply_note_modifications(self, notes):
        self.notes = notes

    def fire(self):
        self.playing = True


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


class Slot:
    def __init__(self, song):
        self.song, self.clip = song, None

    @property
    def has_clip(self):
        return self.clip is not None

    def fire(self):
        if self.clip is None:
            self.clip = Clip()
            self.t0 = self.song.current_song_time
            self.song.is_playing = True
        elif self.clip.is_recording:
            self.clip.loop_end = self.clip.end_marker = self.song.current_song_time - self.t0
        else:
            self.clip.playing = True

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
    return song, fl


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
    for t in song.tracks:
        for s in t.clip_slots:
            if s.clip:
                s.clip.is_recording = False
    fl.run_scheduled()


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
    slot.fire = lambda: setattr(slot, 'is_triggered', True)
    press(fl, song, 16, keys); play(song, 4)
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
    slot.fire = lambda: setattr(slot, 'is_triggered', True)
    press(fl, song, 16, drums); play(song, 4)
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
    slot.fire = lambda: setattr(slot, 'is_triggered', True)    # Live counts in first
    press(fl, song, 16, drums)
    assert status(fl)['state'] == 'recording_first'
    play(song, 0.5)
    assert press(fl, song, 16) == 'FirstLoop: cancelled'      # a quick second press still cancels


def test_a_deleted_recording_is_noticed_and_redo_records_it_again():
    song, fl = setup()
    drums, _, keys = song.tracks
    press(fl, song, 16, drums); play(song, 8); press(fl, song, 16); settle(fl, song)
    first = drums.clip_slots[0].clip
    press(fl, song, 16, keys); play(song, 2)
    status(fl)                              # the poll sees the clip ...
    keys.clip_slots[0].delete_clip()
    assert status(fl)['state'] == 'idle'    # ... and that it's gone
    assert fl.msgs[-1] == 'FirstLoop: the loop being recorded was deleted - press loop to record again'
    assert song.clip_trigger_quantization == 'q_bar'
    press(fl, song, 16, keys)               # the poll already forgot it: a fresh press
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


def test_later_loops_keep_tempo_and_quantization():
    song, fl = setup()
    drums, mic, keys = song.tracks
    press(fl, song, 16, drums); play(song, 8); press(fl, song, 16); settle(fl, song)
    press(fl, song, 16, keys)
    assert song.clip_trigger_quantization == 'q_bar'
    play(song, 5.3); press(fl, song, 16); settle(fl, song)
    assert abs(song.tempo - 120.0) < 1e-6
    assert keys.clip_slots[0].has_clip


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


def test_without_arrangement_record_the_jump_leaves_it_alone():
    song, fl = setup()
    song.record_mode = False
    drums = song.tracks[0]
    press(fl, song, 16, drums); play(song, 7.3); press(fl, song, 16)
    assert song.record_mode is False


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
    assert press(fl, song, 16, keys).endswith('tempo stays 120.00)')
    assert press(fl, song, 16) == 'FirstLoop: cancelled'
    settle(fl, song)
    assert not any(s.has_clip for s in keys.clip_slots)
    press(fl, song, 16, keys)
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
    press(fl, song, 16, mic); play(song, 4); press(fl, song, 16); settle(fl, song)
    assert len(song.tracks) == 3            # mic wasn't playing yet: no copy
    press(fl, song, 16, mic)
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
    bank_a = [36 + i for i in range(8)] + [48, 50, 51]
    bank_b = [35 + 16 + p for p in (9, 11, 12, 13, 14, 15, 16)]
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
    assert fl.msgs[0] == 'FirstLoop: ready (A4 loop, A3 redo, A1 save section, A9-10 sections)'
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
        press(fl, song, 16, mic); play(song, 4); press(fl, song, 16); settle(fl, song)
        mic = song.view.selected_track
    assert [t.name for t in song.tracks] == ['Drums - Organic', 'Mic - Clean', 'Mic - Clean 2', 'S61 - Keys']
    press(fl, song, 16, mic)                # a layer on the layer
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


if __name__ == '__main__':
    tests = [f for name, f in sorted(globals().items()) if name.startswith('test_')]
    for t in tests:
        t()
        print('ok  ', t.__name__)
    print('%d tests passed' % len(tests))
