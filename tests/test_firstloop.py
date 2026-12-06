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
import firstloop  # noqa: E402,F401  the package Live loads
import firstloop.FirstLoop as FL  # noqa: E402
import firstloop.settings as S  # noqa: E402


# ------------------------------------------------------------ simulated Live --
class Note:
    def __init__(self, t, d):
        self.start_time, self.duration = t, d


class Clip:
    is_midi_clip = True

    def __init__(self):
        self.is_recording = True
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
        self.name, self.arm = name, False
        self.clip_slots = [Slot(song) for _ in range(4)]
        self.arrangement_clips = ['arr1', 'arr2']

    @property
    def playing_slot_index(self):
        for i, s in enumerate(self.clip_slots):
            if s.clip and s.clip.playing:
                return i
        return -1

    def delete_clip(self, clip):
        self.arrangement_clips.remove(clip)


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


def press(fl, song, pad, track=None):
    if track is not None:
        song.view.selected_track = track
    BE.REG[35 + pad].l(100)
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


def test_cancel_and_redo():
    song, fl = setup()
    keys = song.tracks[2]
    press(fl, song, 16, song.tracks[0]); play(song, 8); press(fl, song, 16); settle(fl, song)
    assert press(fl, song, 16, keys).endswith('tempo stays 120.00)')
    assert press(fl, song, 16) == 'FirstLoop: cancelled'
    settle(fl, song)
    assert not any(s.has_clip for s in keys.clip_slots)
    press(fl, song, 16, keys)
    first = fl._take['slot']
    play(song, 2)
    press(fl, song, 15)                     # redo while recording
    settle(fl, song)
    assert not first.has_clip and fl._take is not None and len(song.tracks) == 3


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


def test_pads_work_on_every_bank():
    setup()
    assert sorted(BE.REG) == sorted(n + o for n in [36 + i for i in range(8)] + [48, 50, 51] for o in (0, 16, 32))



# --------------------------------------------------- settings, status, names --
def test_settings_check_falls_back_per_value():
    cfg, problems = S.check({})
    assert cfg == S.DEFAULTS and problems == []
    cfg, problems = S.check({'bars': 8, 'bpm_min': 'fast', 'align_grid': 1, 'channel': 17,
                             'colour': 'red', 'pads': {'16': 'loop', '17': 'redo', '2': 'dance'}})
    assert cfg['bars'] == 8 and cfg['bpm_min'] == 80.0 and cfg['align_grid'] is True
    assert cfg['channel'] == 10 and cfg['pads'] == {'16': 'loop'}
    assert len(problems) == 6
    cfg, problems = S.check({'bpm_min': 150, 'bpm_max': 100})
    assert (cfg['bpm_min'], cfg['bpm_max']) == (80.0, 160.0) and problems
    assert S.section_pads({'9': 'section', '1': 'loop', '3': 'section'}) == [3, 9]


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
    assert fl.msgs[0] == 'FirstLoop: ready (4 loop, 3 redo, 1 save section, 9-10 sections)'
    assert sorted(BE.REG) == sorted(35 + p + o for p in (1, 3, 4, 9, 10) for o in (0, 16, 32))
    assert 'no section 1 yet - pad 1 saves' in press(fl, song, 9)
    assert 'section 1 (pad 9)' in press(fl, song, 1)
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
    assert [x['pad'] for x in st['sections']] == list(range(1, 9))
    press(fl, song, 16, drums)
    assert status(fl)['state'] == 'recording_first'
    play(song, 8); press(fl, song, 16)
    assert status(fl)['state'] == 'fitting'
    settle(fl, song)
    st = status(fl)
    assert st['state'] == 'idle' and st['tempo'] == 120.0
    assert st['first_loop'] == {'track': 'Drums - Organic', 'bars': 4}
    press(fl, song, 13)
    st = status(fl)
    assert st['sections'][0] == {'pad': 1, 'name': 'Section 1'} and st['sections'][1]['name'] is None
    assert st['message'].startswith('saved what is playing')
    drums.clip_slots[0].clip = None
    assert status(fl)['first_loop'] is None
    fl.disconnect()
    assert status(fl)['running'] is False


def test_presses_reach_the_status_at_once():
    song, fl = setup()
    assert status(fl)['press'] is None
    BE.REG[35 + 3 + 16].l(100)              # pad 3 on bank B: no section yet
    BE.REG[35 + 3 + 16].l(0)                # releasing it is not a press
    with open(S.STATUS_PATH) as f:          # written by the press, before any poll
        st = json.load(f)
    assert st['press'] == {'pad': 3, 'bank': 'B', 'count': 1}
    assert 'no section 3 yet' in st['message']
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
    assert clip.name == '★ first loop (4 bars)' and clip.color == FL.FIRST_LOOP_COLOR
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
    assert FL._pads_text([1, 2, 3, 5, 9, 10]) == '1-3, 5, 9-10'


if __name__ == '__main__':
    tests = [f for name, f in sorted(globals().items()) if name.startswith('test_')]
    for t in tests:
        t()
        print('ok  ', t.__name__)
    print('%d tests passed' % len(tests))
