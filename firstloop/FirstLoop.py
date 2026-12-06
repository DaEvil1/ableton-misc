# FirstLoop - a "first loop" button for Ableton Live 12 (Remote Script).
#
# Press the trigger pad once to start recording a clip on the selected track,
# press it again to close the loop. Live's tempo is then set so the loop is
# exactly BARS bars long, the clip is fitted to the new tempo, and (with
# ALIGN_GRID) the song's bar grid is moved so bar 1 falls where you closed
# the loop. Arrangement recording can run the whole time.
#
# Install: see README.txt next to this file.

import math
import time
import traceback

import Live
from _Framework.ControlSurface import ControlSurface
from _Framework.ButtonElement import ButtonElement
from _Framework.InputControlElement import MIDI_NOTE_TYPE, MIDI_CC_TYPE

# ---------------------------------------------------------------- settings --
TRIGGER_TYPE = 'note'      # 'note' (a pad or key) or 'cc' (a button sending CC)
TRIGGER_CHANNEL = 10       # 1-16; MPD218 pads send on channel 10
# MPD218 pads (factory preset), the same on banks A, B and C:
#   13  14  15  16      16 = loop, 15 = redo, 13 = save what's playing as a section
#    9  10  11  12
#    5   6   7   8      1-8 = launch section 1-8
#    1   2   3   4
BANK_OFFSETS = (0, 16, 32)       # bank A starts at note 36, B at 52, C at 68
def _pad(n):
    return tuple(35 + n + o for o in BANK_OFFSETS)
TRIGGER_NUMBERS = _pad(16)
REDO_NUMBERS = _pad(15)
SAVE_SECTION_NUMBERS = _pad(13)
SECTION_PADS = tuple(range(1, 9))
BARS = 4                   # how many bars the first loop counts as
BPM_RANGE = (80.0, 160.0)  # if the tempo lands outside this, BARS is halved/doubled
ALIGN_GRID = True          # move the bar grid so bar 1 = the moment you close the loop
CANCEL_UNDER_SECONDS = 1.0 # a second press sooner than this cancels the take
NEW_TRACK_FOR_LAYERS = True  # pad 16 on a track that is already playing a loop
                             # records the new layer on a fresh copy of that track
# ---------------------------------------------------------------------------


def create_instance(c_instance):
    return FirstLoop(c_instance)


class FirstLoop(ControlSurface):

    def __init__(self, c_instance):
        ControlSurface.__init__(self, c_instance)
        self._take = None
        self._saved = None
        self._last = None      # (track, slot) of the last finished loop, for redo
        self._first = None     # (slot, clip) of the loop that set the tempo
        self._sections = [None] * len(SECTION_PADS)   # scene saved on each section pad
        with self.component_guard():
            msg_type = MIDI_NOTE_TYPE if TRIGGER_TYPE == 'note' else MIDI_CC_TYPE
            self._buttons = []
            pads = [(TRIGGER_NUMBERS, self._on_press), (REDO_NUMBERS, self._on_redo),
                    (SAVE_SECTION_NUMBERS, self._on_save_section)]
            for n in SECTION_PADS:
                pads.append((_pad(n), self._section_launcher(n)))
            for numbers, listener in pads:
                for number in numbers:
                    button = ButtonElement(True, msg_type, TRIGGER_CHANNEL - 1, number)
                    button.add_value_listener(listener)
                    self._buttons.append((button, listener))
        self._say('ready (16 loop, 15 redo, 13 save section, 1-8 sections)')

    def disconnect(self):
        try:
            for button, listener in self._buttons:
                button.remove_value_listener(listener)
        except Exception:
            pass
        self._restore_settings()
        ControlSurface.disconnect(self)

    # ----------------------------------------------------------- helpers --
    def _say(self, text):
        self.show_message('FirstLoop: ' + text)
        self.log_message('FirstLoop: ' + text)

    def _later(self, ticks, func, *args):
        # Live calls a scheduled callback with no argument when the parameter
        # is None, and with the parameter otherwise; a no-argument closure
        # works either way.
        def run(*_ignored):
            try:
                func(*args)
            except Exception:
                self.log_message(traceback.format_exc())
                self._say('error while finishing the loop (details in Log.txt)')
                self._take = None
                self._restore_settings()
        self.schedule_message(ticks, run)

    def _first_exists(self):
        # True while the tempo-setting loop of this set is still there
        if self._first is None:
            return False
        try:
            slot, clip = self._first
            return slot.has_clip and slot.clip == clip
        except Exception:       # another set was opened
            self._first = None
            return False

    def _beats_per_bar(self):
        song = self.song()
        return song.signature_numerator * 4.0 / song.signature_denominator

    def _save_settings(self):
        song = self.song()
        if self._saved is None:     # keep the user's own values across a redo
            self._saved = (song.clip_trigger_quantization, song.midi_recording_quantization)
        song.clip_trigger_quantization = Live.Song.Quantization.q_no_q
        song.midi_recording_quantization = Live.Song.RecordingQuantization.rec_q_no_q

    def _restore_settings(self):
        if self._saved is None:
            return
        song = self.song()
        try:
            song.clip_trigger_quantization, song.midi_recording_quantization = self._saved
        except Exception:
            self.log_message(traceback.format_exc())
        self._saved = None

    def _target_slot(self, track):
        song = self.song()
        slots = list(track.clip_slots)
        scenes = list(song.scenes)
        try:
            idx = scenes.index(song.view.selected_scene)
        except ValueError:
            idx = 0
        if idx < len(slots) and not slots[idx].has_clip:
            return slots[idx]
        for slot in slots:
            if not slot.has_clip:
                return slot
        song.create_scene(-1)
        return list(track.clip_slots)[-1]

    # ---------------------------------------------------------- sections --
    def _live_sections(self):
        # a section whose scene was deleted (or that belongs to another set) frees its pad
        try:
            scenes = list(self.song().scenes)
            self._sections = [s if s is not None and s in scenes else None for s in self._sections]
        except Exception:
            self._sections = [None] * len(SECTION_PADS)
        return self._sections

    def _on_save_section(self, value):
        if not value:
            return
        try:
            song = self.song()
            sections = self._live_sections()
            if None not in sections:
                self._say('all %d section pads are used' % len(SECTION_PADS))
                return
            n = sections.index(None) + 1
            before = list(song.scenes)
            song.capture_and_insert_scene()
            new = [s for s in song.scenes if s not in before]
            if not new:
                self._say('could not save the section')
                return
            scene = new[0]
            sections[n - 1] = scene
            scene.name = 'Section %d' % n
            self._say('saved what is playing as section %d (pad %d)' % (n, n))
        except Exception as e:
            self.log_message(traceback.format_exc())
            self._say('error: %s (details in Log.txt)' % e)

    def _section_launcher(self, n):
        def launch(value):
            if not value:
                return
            try:
                sections = self._live_sections()
                if sections[n - 1] is None:
                    self._say('no section %d yet - pad 13 saves what is playing' % n)
                    return
                sections[n - 1].fire()
                self._say('section %d' % n)
            except Exception as e:
                self.log_message(traceback.format_exc())
                self._say('error: %s (details in Log.txt)' % e)
        return launch

    # ----------------------------------------------------------- presses --
    def _on_press(self, value):
        if not value:
            return
        try:
            take = self._take
            if take is not None and 'closed_at' in take:
                if time.time() - take['closed_at'] < 2.0:
                    return              # still fitting the last loop
                self._take = None       # stuck: forget it and start fresh
                self._restore_settings()
            if self._take is None:
                self._start(layer=NEW_TRACK_FOR_LAYERS)
            else:
                self._close()
        except Exception as e:
            self.log_message(traceback.format_exc())
            self._say('error: %s (details in Log.txt)' % e)
            self._take = None
            self._restore_settings()

    def _on_redo(self, value):
        if not value:
            return
        try:
            take = self._take
            if take is not None and 'closed_at' in take and time.time() - take['closed_at'] >= 2.0:
                self._last = (take['track'], take['slot'])
                self._take = take = None
                self._restore_settings()
            if take is not None:
                if 'closed_at' in take:
                    return              # still fitting the loop; a moment later redo works
                # redo while recording: throw this take away and start over
                take['slot'].stop()
                self._take = None
                self._later(2, self._delete_cancelled, take['slot'])
                self._start(take['track'], set_tempo=take['set_tempo'])
            elif self._last is not None:
                track, slot = self._last
                self._last = None
                if slot.has_clip:
                    slot.delete_clip()   # if this was the first loop, the next one sets the tempo again
                self._start(track, slot)
            else:
                self._say('no loop to redo')
        except Exception as e:
            self.log_message(traceback.format_exc())
            self._say('error: %s (details in Log.txt)' % e)
            self._take = None
            self._restore_settings()

    def _start(self, track=None, slot=None, set_tempo=None, layer=False):
        song = self.song()
        if track is None:
            track = song.view.selected_track
        if not getattr(track, 'can_be_armed', False):
            self._say('select the audio or MIDI track to loop first')
            return
        if layer and track.playing_slot_index >= 0:
            track = self._new_layer_track(track)
            slot = None
        if not track.arm:
            track.arm = True
        if slot is None or slot.has_clip:
            slot = self._target_slot(track)
        if set_tempo is None:
            set_tempo = not self._first_exists()
        if set_tempo:
            self._save_settings()   # start and stop exactly on the presses
        slot.fire()
        self._take = {
            'set_tempo': set_tempo,
            'track': track,
            'slot': slot,
            'start_beat': song.current_song_time,
            'start_wall': time.time(),
            'tempo': song.tempo,
            'was_playing': song.is_playing,
        }
        if set_tempo:
            self._say('recording the first loop on "%s" - press again to close it and set the tempo' % track.name)
        else:
            self._say('recording on "%s" - press again to close the loop (tempo stays %.2f)' % (track.name, song.tempo))

    def _new_layer_track(self, src):
        # what you did by hand for the choir: copy the track, empty the copy
        song = self.song()
        idx = list(song.tracks).index(src)
        song.duplicate_track(idx)
        new = list(song.tracks)[idx + 1]
        for slot in new.clip_slots:
            if slot.has_clip:
                slot.delete_clip()
        try:    # the copy also got the original's arrangement recording; remove it
            for clip in list(new.arrangement_clips):
                new.delete_clip(clip)
        except Exception:
            self.log_message(traceback.format_exc())
            self._say('new layer track made, but its copied arrangement clips could not be removed')
        src.arm = False         # so the input isn't heard and recorded twice
        song.view.selected_track = new
        return new

    def _close(self):
        song = self.song()
        take = self._take
        slot = take['slot']
        old_tempo = take['tempo']

        wall = time.time() - take['start_wall']
        beats = song.current_song_time - take['start_beat']
        secs = beats * 60.0 / old_tempo if take['was_playing'] and beats > 0 else wall

        if secs < CANCEL_UNDER_SECONDS:
            slot.stop()
            self._take = None
            self._later(2, self._delete_cancelled, slot)
            self._say('cancelled')
            return

        if not take['set_tempo']:
            # a later loop: the tempo is already set, so Live ends the
            # recording on the bar line as usual and the clip loops
            slot.fire()
            self._take = None
            self._last = (take['track'], slot)
            self._say('loop on "%s" - redo pad to record it again' % take['track'].name)
            return

        bars, tempo = self._fit(secs)
        take['bars'] = bars
        take['loop_beats'] = bars * self._beats_per_bar()
        take['closed_at'] = time.time()

        slot.fire()                     # end recording, clip starts looping now
        song.tempo = tempo
        if ALIGN_GRID:
            bpb = self._beats_per_bar()
            now = song.current_song_time
            target = math.ceil(now / bpb - 1e-6) * bpb
            if target - now > 1e-3:
                song.current_song_time = target
                if slot.has_clip and not slot.clip.is_recording:
                    slot.clip.fire()    # restart the loop on the new bar 1
        take['tries'] = 0
        self._later(1, self._finish)
        self._say('%d bars at %.2f BPM' % (bars, tempo))

    def _fit(self, secs):
        bpb = self._beats_per_bar()
        bars = BARS
        tempo = bars * bpb * 60.0 / secs
        lo, hi = BPM_RANGE
        while tempo >= hi and bars > 1:
            bars //= 2
            tempo = bars * bpb * 60.0 / secs
        while tempo < lo and bars < 64:
            bars *= 2
            tempo = bars * bpb * 60.0 / secs
        return bars, max(20.0, min(999.0, tempo))

    def _delete_cancelled(self, slot, tries=0):
        try:
            if slot.has_clip:
                if slot.clip.is_recording and tries < 10:
                    self._later(1, self._delete_cancelled, slot, tries + 1)
                    return
                slot.delete_clip()
        finally:
            if self._take is None:      # a redo may already be recording again
                self._restore_settings()

    # ------------------------------------------- fit the clip to the tempo --
    def _finish(self):
        take = self._take
        if take is None:
            return
        slot = take['slot']
        if not slot.has_clip or slot.clip.is_recording:
            take['tries'] += 1
            if take['tries'] < 20:
                self._later(1, self._finish)
                return
            self._say('the clip did not finish recording; left as it is')
            self._take = None
            self._restore_settings()
            return
        try:
            clip = slot.clip
            song = self.song()
            old_len = clip.loop_end - clip.loop_start
            loop_beats = take['loop_beats']
            k = loop_beats / old_len
            # exact tempo from the recorded clip length (the press timing is approximate)
            exact = take['tempo'] * k
            if abs(song.tempo - exact) > 0.001:
                song.tempo = max(20.0, min(999.0, exact))

            if clip.is_midi_clip:
                self._scale_midi(clip, k, loop_beats)
            else:
                self._scale_audio(clip, k, loop_beats)
            self._last = (take['track'], slot)
            self._first = (slot, clip)
            self._say('%d-bar loop on "%s", %.2f BPM - redo pad to record it again'
                      % (take['bars'], take['track'].name, song.tempo))
        except Exception:
            self.log_message(traceback.format_exc())
            self._say('the loop was recorded but could not be fitted (details in Log.txt)')
        finally:
            self._take = None
            self._restore_settings()

    def _set_loop(self, clip, loop_beats):
        if clip.loop_end < loop_beats:
            clip.end_marker = loop_beats
            clip.loop_end = loop_beats
        clip.loop_start = 0.0
        clip.start_marker = 0.0
        clip.loop_end = loop_beats
        clip.end_marker = loop_beats
        clip.looping = True

    def _scale_midi(self, clip, k, loop_beats):
        notes = clip.get_notes_extended(0, 128, -10000.0, 100000.0)
        if k > 1:
            self._set_loop(clip, loop_beats)
        for n in notes:
            n.start_time = n.start_time * k
            n.duration = n.duration * k
        clip.apply_note_modifications(notes)
        self._set_loop(clip, loop_beats)

    def _scale_audio(self, clip, k, loop_beats):
        try:
            if not clip.warping:
                clip.warping = True
            markers = sorted(clip.warp_markers, key=lambda m: m.beat_time, reverse=(k > 1))
            for m in markers:
                if m.beat_time > 1e-6:
                    clip.move_warp_marker(m.beat_time, m.beat_time * (k - 1.0))
            self._set_loop(clip, loop_beats)
        except Exception:
            self.log_message(traceback.format_exc())
            # fall back: play the recording at its own speed
            clip.warping = False
            self._say('audio loop left unwarped (warp markers could not be moved)')
