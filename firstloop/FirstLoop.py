# FirstLoop - a "first loop" button for Ableton Live 12 (Remote Script).
#
# Press the trigger pad once to start recording a clip on the selected track,
# press it again to close the loop. Live's tempo is then set so the loop is
# exactly 4 bars long (the bars setting), the clip is fitted to the new
# tempo, and (with align_grid) the song's bar grid is moved so bar 1 falls
# where you closed the loop. Arrangement recording can run the whole time.
#
# Pad bank B has helpers (undo, mute, select track, metronome, ...) and the
# knobs change tempo, volume, sends, pitch and a macro; bank C is left for
# playing. Install: see README.txt next to this file. The settings (bars, BPM
# range, pad and knob layout, ...) are in settings.py and settings.json;
# panel.py edits them and shows what FirstLoop is doing.

import math
import os
import re
import time
import traceback

import Live
from _Framework.ControlSurface import ControlSurface
from _Framework.ButtonElement import ButtonElement
from _Framework.EncoderElement import EncoderElement
from _Framework.InputControlElement import MIDI_NOTE_TYPE, MIDI_CC_TYPE

from . import settings as S

def _note(bank, n):
    # MPD218 pad n sends note 35 + n on bank A, 16 higher on B, 32 on C
    return 35 + n + 16 * S.BANKS.index(bank)


POLL_TICKS = 5             # check settings.json and update the status about twice a second
STATUS_HEARTBEAT = 3.0     # seconds; the status is rewritten at least this often
FIRST_LOOP_COLOR = 0xFFC800  # Live picks the nearest colour in its palette
PANEL_DELAY_POLLS = 6      # open the panel about 3 s after Live loads FirstLoop
TEMPO_STEP = 0.5           # BPM per knob step
PITCH_STEPS = 3            # knob steps per semitone
TURN_STATUS_GAP = 0.1      # seconds; a turning knob updates the status at most this often
AUDIO_END_MARGIN = 0.005   # seconds; the end warp marker stays this far inside the audio


def create_instance(c_instance):
    return FirstLoop(c_instance)


class FirstLoop(ControlSurface):

    def __init__(self, c_instance):
        ControlSurface.__init__(self, c_instance)
        self._take = None
        self._saved = None
        self._last = None      # (track, slot) of the last finished loop, for redo
        self._first = None     # (slot, clip) of the loop that set the tempo
        self._first_info = None  # its track name and bar count, for the panel
        self._message = ''
        self._polling = True
        self._poll_failed = False
        self._status_written = (None, 0.0)
        self._restart_needed = False
        self._last_press = None  # the last pad Live got from the MPD218, for the panel
        self._last_turn = None   # the last knob turned, for the panel
        self._turn_written = 0.0
        self._knob_pos = {}      # last value of each knob in absolute mode
        self._pitch = [None, 0]  # the clip the pitch knob is changing, steps not yet a semitone
        self._midi_shift = []    # (clip, semitones) the pitch knob moved MIDI clips by
        self._polls = 0
        # the pad layout, channel and trigger type in self._cfg stay as Live
        # started with them; everything else follows settings.json
        self._settings_mtime = S.mtime(S.SETTINGS_PATH)
        self._cfg, self._problems = S.load()
        self._section_pads = S.section_pads(self._cfg['pads'])
        self._sections = [None] * len(self._section_pads)   # scene saved on each section pad
        actions = {'loop': self._on_press, 'redo': self._on_redo,
                   'save_section': self._on_save_section,
                   'undo': self._pressed(self._on_undo),
                   'mute': self._pressed(self._on_mute),
                   'prev_track': self._pressed(lambda: self._on_select(-1)),
                   'next_track': self._pressed(lambda: self._on_select(1)),
                   'stop_clips': self._pressed(self._on_stop_clips),
                   'metronome': self._pressed(self._on_metronome),
                   'tempo_reset': self._pressed(self._on_tempo_reset)}
        with self.component_guard():
            msg_type = MIDI_NOTE_TYPE if self._cfg['trigger_type'] == 'note' else MIDI_CC_TYPE
            self._buttons = []
            for key, role in sorted(self._cfg['pads'].items(), key=lambda kv: S.sort_key(kv[0])):
                if role == 'section':
                    listener = self._section_launcher(self._section_pads.index(key) + 1)
                else:
                    listener = actions[role]
                bank, n = S.pad_key(key)
                button = ButtonElement(True, msg_type, self._cfg['channel'] - 1, _note(bank, n))
                counted = self._counted(n, bank, listener)
                button.add_value_listener(counted)
                self._buttons.append((button, counted))
            # every knob on every control bank, so the panel sees them all;
            # what each one does is looked up when it turns
            seen = set()
            for i, cc in enumerate(self._cfg['knob_ccs']):
                if cc in seen:
                    continue
                seen.add(cc)
                knob = EncoderElement(MIDI_CC_TYPE, self._cfg['knob_channel'] - 1, cc,
                                      Live.MidiMap.MapMode.absolute)
                listener = self._knob_listener('%s%d' % (S.BANKS[i // 6], i % 6 + 1))
                knob.add_value_listener(listener)
                self._buttons.append((knob, listener))
        self._say('ready (%s)' % self._layout_text())
        self._report_problems()
        self._schedule_poll()

    def disconnect(self):
        self._polling = False
        try:
            for button, listener in self._buttons:
                button.remove_value_listener(listener)
        except Exception:
            pass
        self._restore_settings()
        try:
            S.write_json(S.STATUS_PATH, {'running': False, 'time': time.time(),
                                         'message': 'FirstLoop stopped (Live closed or the script was turned off)'})
        except Exception:
            pass
        ControlSurface.disconnect(self)

    # ----------------------------------------------------------- helpers --
    def _say(self, text, log=True):
        self._message = text
        self.show_message('FirstLoop: ' + text)
        if log:
            self.log_message('FirstLoop: ' + text)

    def _pads_for(self, role):
        return sorted((p for p, r in self._cfg['pads'].items() if r == role), key=S.sort_key)

    def _layout_text(self):
        parts = []
        for role, label in (('loop', 'loop'), ('redo', 'redo'), ('save_section', 'save section')):
            pads = self._pads_for(role)
            if pads:
                parts.append('%s %s' % (_keys_text(pads), label))
        if self._section_pads:
            parts.append('%s sections' % _keys_text(self._section_pads))
        others = [p for p, r in self._cfg['pads'].items() if r not in S.ROLES[:4]]
        if others:
            parts.append('%s helpers' % _keys_text(sorted(others, key=S.sort_key)))
        return ', '.join(parts) or 'no pads set up'

    def _report_problems(self):
        if not self._problems:
            return
        for p in self._problems:
            self.log_message('FirstLoop settings: ' + p)
        self._say('settings.json: %s%s' % (self._problems[0],
                  ' (and %d more in Log.txt)' % (len(self._problems) - 1) if len(self._problems) > 1 else ''))

    def _counted(self, pad, bank, listener):
        # note the press for the panel, and update the status right away
        # instead of at the next poll, so the panel can flash the pad
        def pressed(value):
            if value:
                count = self._last_press['count'] + 1 if self._last_press else 1
                self._last_press = {'pad': pad, 'bank': bank, 'count': count}
            listener(value)
            if value:
                try:
                    self._write_status()
                except Exception:
                    pass        # the poll reports it
        return pressed

    def _pressed(self, action):
        # a pad that does one thing per press
        def listener(value):
            if not value:
                return
            try:
                action()
            except Exception as e:
                self.log_message(traceback.format_exc())
                self._say('error: %s (details in Log.txt)' % e)
        return listener

    # ------------------------------------------- settings file and status --
    def _schedule_poll(self):
        # Live calls a scheduled callback with no argument when the parameter
        # is None (see _later); poll takes either.
        def poll(*_ignored):
            if not self._polling:
                return
            self._polls += 1
            if self._polls == PANEL_DELAY_POLLS and self._cfg['open_panel_with_live']:
                self._open_panel()
            for step in (self._check_settings, self._check_take, self._write_status):
                try:
                    step()
                except Exception:
                    if not self._poll_failed:   # log once, not twice a second
                        self._poll_failed = True
                        self.log_message(traceback.format_exc())
            self.schedule_message(POLL_TICKS, poll)
        self.schedule_message(POLL_TICKS, poll)

    def _open_panel(self):
        try:
            _launch_panel(os.getpid())      # Live's own process: the panel closes with it
        except Exception:
            self.log_message(traceback.format_exc())
            self._say('could not open the panel (details in Log.txt); start it with the FirstLoop shortcut')

    def _check_settings(self):
        m = S.mtime(S.SETTINGS_PATH)
        if m == self._settings_mtime:
            return
        self._settings_mtime = m
        cfg, self._problems = S.load()
        self._restart_needed = any(cfg[k] != self._cfg[k] for k in S.RESTART_KEYS)
        for k, v in cfg.items():
            if k not in S.RESTART_KEYS:
                self._cfg[k] = v
        if self._problems:
            self._report_problems()
        elif self._restart_needed:
            self._say('settings updated; restart Live to use the new pad layout')
        else:
            self._say('settings updated')

    def _take_gone(self, take, seen_only=False):
        # True when the clip being recorded, or its track, was deleted in Live.
        # Until Live makes the clip (during a count-in) the slot is empty but
        # triggered; seen_only also waits for the clip to have been there.
        try:
            if take['track'] not in list(self.song().tracks):
                return True
            slot = take['slot']
            if slot.has_clip:
                take['seen'] = True
                return False
            if _attr(slot, 'is_triggered', False):
                return False
        except Exception:
            return True
        return take.get('seen', False) or not seen_only

    def _drop_gone_take(self, seen_only=False):
        # Forget a take whose clip was deleted. Closing it would fire its now
        # empty slot, which starts a new recording instead of ending one.
        take = self._take
        if take is None or 'closed_at' in take or not self._take_gone(take, seen_only):
            return None
        self._take = None
        self._restore_settings()
        return take

    def _check_take(self):
        if self._drop_gone_take(seen_only=True) is not None:
            self._say('the loop being recorded was deleted - press loop to record again')

    def _status(self):
        song = self.song()
        take = self._take
        if take is None:
            state = 'idle'
        elif 'closed_at' in take:
            state = 'fitting'
        elif take['set_tempo']:
            state = 'recording_first'
        else:
            state = 'recording'
        return {
            'running': True,
            'state': state,
            'take_track': _name(take['track']) if take else None,
            'selected_track': _name(song.view.selected_track),
            'tempo': round(song.tempo, 2),
            'first_loop': dict(self._first_info) if self._first_info and self._first_exists() else None,
            'sections': [{'pad': p, 'name': _name(s) if s is not None else None}
                         for p, s in zip(self._section_pads, self._live_sections())],
            'selected_muted': _attr(song.view.selected_track, 'mute'),
            'metronome': _attr(song, 'metronome'),
            'pads': self._cfg['pads'],
            'channel': self._cfg['channel'],
            'trigger_type': self._cfg['trigger_type'],
            'knobs': dict(self._cfg['knobs']),
            'knob_values': dict((k, self._knob_value(r)) for k, r in self._cfg['knobs'].items()),
            'knob_channel': self._cfg['knob_channel'],
            'knob_ccs': self._cfg['knob_ccs'],
            'restart_needed': self._restart_needed,
            'problems': list(self._problems),
            'message': self._message,
            'press': self._last_press,
            'turn': self._last_turn,
        }

    def _write_status(self):
        status = self._status()
        now = time.time()
        last, at = self._status_written
        if status == last and now - at < STATUS_HEARTBEAT:
            return
        try:
            S.write_json(S.STATUS_PATH, dict(status, time=now))
        except OSError:
            return              # e.g. the panel is reading it right now; next time
        self._status_written = (status, now)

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
            self._sections = [None] * len(self._section_pads)
        return self._sections

    def _on_save_section(self, value):
        if not value:
            return
        try:
            song = self.song()
            sections = self._live_sections()
            if None not in sections:
                self._say('all %d section pads are used' % len(self._section_pads))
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
            self._say('saved what is playing as section %d (pad %s)' % (n, self._section_pads[n - 1]))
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
                    save = self._pads_for('save_section')
                    self._say('no section %d yet - %s saves what is playing'
                              % (n, 'pad %s' % save[0] if save else 'a save section pad'))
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
            self._drop_gone_take()      # deleted in Live: this press records again
            if self._take is None:
                self._start(layer=self._cfg['new_track_for_layers'])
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
            gone = self._drop_gone_take()
            if gone is not None:
                # deleted in Live while recording: record it again, like a redo
                track = gone['track'] if gone['track'] in list(self.song().tracks) else None
                self._start(track)
                return
            if take is not None:
                if 'closed_at' in take:
                    return              # still fitting the loop; a moment later redo works
                # redo while recording: throw this take away and start over
                self._take = None
                self._throw_away(take['slot'])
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
            playing = track.clip_slots[track.playing_slot_index]
            if playing.has_clip and playing.clip.is_recording:
                playing.fire()          # Live can't copy a track while it records
                self._say('"%s" was still recording - stopped it; press again for a new layer' % track.name)
                return
            track = self._new_layer_track(track)
            slot = None
        armed_now = not track.arm
        if slot is None or slot.has_clip:
            slot = self._target_slot(track)
        if set_tempo is None:
            set_tempo = not self._first_exists()
        if set_tempo:
            self._save_settings()   # start and stop exactly on the presses
        # With Arrangement Record on, Live doesn't start recording at once on
        # a track armed in the same moment: the press does nothing (seen in
        # Live 12.4). Arrangement Record is off while arming and launching,
        # and on again straight after: that records, and the arrangement
        # keeps it. Only for a launch that starts at once; one that waits for
        # the quantization line records anyway, and would be cancelled by it.
        immediate = set_tempo or song.clip_trigger_quantization == Live.Song.Quantization.q_no_q
        around = armed_now and immediate and bool(getattr(song, 'record_mode', False))
        if around:
            song.record_mode = False
        try:
            if armed_now:
                track.arm = True
            slot.fire()
        finally:
            if around:
                song.record_mode = True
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
        if self._cfg['name_in_live']:
            try:
                new.name = _layer_name(src.name, [t.name for t in song.tracks if t != new])
            except Exception:
                self.log_message(traceback.format_exc())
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

        if secs < self._cfg['cancel_under_seconds']:
            slot.stop()
            self._take = None
            self._later(2, self._delete_cancelled, slot)
            self._say('cancelled')
            return

        if not (slot.has_clip and slot.clip.is_recording):
            # Live hasn't started recording yet: it waits for the launch
            # quantization line (or a count-in). It would ignore this press
            # and then record until stopped by hand, so cancel instead.
            self._cancel_launch(take['track'], slot)
            self._take = None
            self._later(2, self._delete_cancelled, slot)
            self._say('cancelled - Live had not started recording yet (it starts on the launch quantization line)')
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
        if self._cfg['align_grid']:
            bpb = self._beats_per_bar()
            now = song.current_song_time
            target = math.ceil(now / bpb - 1e-6) * bpb
            if target - now > 1e-3:
                arranging = bool(getattr(song, 'record_mode', False))
                song.current_song_time = target
                if arranging:
                    self._keep_arranging()
                if slot.has_clip and not slot.clip.is_recording:
                    slot.clip.fire()    # restart the loop on the new bar 1
        song.tempo = tempo              # after the jump, so Arrangement Record keeps it
        take['tries'] = 0
        self._later(1, self._finish)
        self._say('%d bars at %.2f BPM' % (bars, tempo))

    def _keep_arranging(self):
        # Moving the song position stops Arrangement Record from keeping
        # anything after it, though its button stays lit (seen in Live 12.4);
        # switching it off and on again records on from the new bar 1. The
        # arrangement then skips the bit of a bar the jump skipped.
        song = self.song()
        try:
            song.record_mode = False
            song.record_mode = True
        except Exception:
            self.log_message(traceback.format_exc())

    def _throw_away(self, slot):
        # a take that is still recording is deleted as it records, like
        # deleting it by hand; Arrangement Record keeps what was played (seen
        # in Live 12.4)
        try:
            if slot.has_clip and slot.clip.is_recording:
                slot.delete_clip()
                return
        except Exception:
            self.log_message(traceback.format_exc())
        slot.stop()
        self._later(2, self._delete_cancelled, slot)

    def _cancel_launch(self, track, slot):
        # Stopping the empty slot doesn't cancel its pending recording (seen
        # in Live 12.4); a newer launch on the same track replaces it: the
        # loop already playing there, else a stop of the track.
        try:
            slots = list(track.clip_slots)
            i = track.playing_slot_index
            if 0 <= i < len(slots) and slots[i] != slot and slots[i].has_clip:
                slots[i].fire()
            else:
                track.stop_all_clips()
        except Exception:
            self.log_message(traceback.format_exc())
            slot.stop()

    def _fit(self, secs):
        bpb = self._beats_per_bar()
        bars = self._cfg['bars']
        tempo = bars * bpb * 60.0 / secs
        lo, hi = self._cfg['bpm_min'], self._cfg['bpm_max']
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

    # ------------------------------------------------------- helper pads --
    def _busy(self):
        if self._take is not None:
            self._say('finish (or redo) the loop first')
            return True
        return False

    def _on_undo(self):
        song = self.song()
        if self._busy():
            return
        if not song.can_undo:
            self._say('nothing to undo')
            return
        song.undo()
        self._say('undo')

    def _on_mute(self):
        song = self.song()
        track = song.view.selected_track
        if track == song.master_track:
            self._say('the master track has no mute')
            return
        track.mute = not track.mute
        self._say('%s "%s"' % ('muted' if track.mute else 'unmuted', track.name))

    def _on_select(self, step):
        song = self.song()
        tracks = list(song.visible_tracks)
        if not tracks:
            return
        current = song.view.selected_track
        if current in tracks:
            i = max(0, min(len(tracks) - 1, tracks.index(current) + step))
        else:                   # a return track or the master: come back from the right
            i = len(tracks) - 1
        song.view.selected_track = tracks[i]
        self._say('selected "%s"' % tracks[i].name)

    def _on_stop_clips(self):
        if self._busy():
            return
        self.song().stop_all_clips()
        self._say('stopping all clips')

    def _on_metronome(self):
        song = self.song()
        song.metronome = not song.metronome
        self._say('metronome %s' % ('on' if song.metronome else 'off'))

    def _first_loop_tempo_busy(self, log=True):
        if self._take is not None and self._take['set_tempo']:
            self._say('the first loop sets the tempo when it closes', log=log)
            return True
        return False

    def _on_tempo_reset(self):
        if self._first_loop_tempo_busy():
            return
        if not (self._first_info and self._first_exists()):
            self._say('no first loop to take the tempo from')
            return
        self.song().tempo = self._first_info['tempo']
        self._say('tempo back to %.2f BPM' % self._first_info['tempo'])

    # ------------------------------------------------------------- knobs --
    def _knob_listener(self, key):
        def turned(value):
            step = self._knob_step(key, value)
            if not step:
                return
            role = self._cfg['knobs'].get(key)
            try:
                if role:
                    getattr(self, '_turn_' + role)(step)
                else:
                    self._say('knob %s does nothing yet (the panel sets it)' % key, log=False)
            except Exception as e:
                self.log_message(traceback.format_exc())
                self._say('error: %s (details in Log.txt)' % e)
            count = self._last_turn['count'] + 1 if self._last_turn else 1
            self._last_turn = {'knob': key, 'count': count}
            now = time.time()
            if now - self._turn_written >= TURN_STATUS_GAP:
                self._turn_written = now
                try:
                    self._write_status()
                except Exception:
                    pass        # the poll reports it
        return turned

    def _knob_step(self, key, value):
        """How many steps the knob moved: relative knobs send 1-63 up and
        127-65 down; for absolute ones it is the change since the last value."""
        if self._cfg['knob_mode'] == 'relative':
            return value if value < 64 else (value - 128 if value > 64 else 0)
        last = self._knob_pos.get(key)
        self._knob_pos[key] = value
        return 0 if last is None else value - last

    def _turn_tempo(self, step):
        if self._first_loop_tempo_busy(log=False):
            return
        song = self.song()
        song.tempo = max(20.0, min(999.0, song.tempo + step * TEMPO_STEP))
        self._say('tempo %.2f BPM' % song.tempo, log=False)

    def _turn_volume(self, step):
        track = self.song().view.selected_track
        _nudge(track.mixer_device.volume, step)
        self._say('"%s" volume %s' % (track.name, _shown(track.mixer_device.volume)), log=False)

    def _turn_send_a(self, step):
        self._turn_send(0, step)

    def _turn_send_b(self, step):
        self._turn_send(1, step)

    def _turn_send(self, i, step):
        song = self.song()
        track = song.view.selected_track
        sends = list(track.mixer_device.sends)
        if i >= len(sends):
            self._say('"%s" has no send %s (add a return track in Live)' % (track.name, 'AB'[i]), log=False)
            return
        _nudge(sends[i], step)
        returns = list(song.return_tracks)
        to = returns[i].name if i < len(returns) else 'return %s' % 'AB'[i]
        self._say('"%s" to %s %s' % (track.name, to, _shown(sends[i])), log=False)

    def _pitch_clip(self):
        # the clip playing on the selected track, else the last loop recorded
        song = self.song()
        track = song.view.selected_track
        i = _attr(track, 'playing_slot_index', -1)
        if i is not None and i >= 0:
            slot = list(track.clip_slots)[i]
            if slot.has_clip:
                return track, slot.clip
        if self._last is not None and self._last[1].has_clip:
            return self._last[0], self._last[1].clip
        return None, None

    def _turn_pitch(self, step):
        track, clip = self._pitch_clip()
        if clip is None:
            self._say('no loop playing on the selected track to change the pitch of', log=False)
            return
        if self._pitch[0] != clip:
            self._pitch = [clip, 0]
        self._pitch[1] += step
        semis = int(self._pitch[1] / float(PITCH_STEPS))     # towards zero
        self._pitch[1] -= semis * PITCH_STEPS
        if semis:
            if clip.is_midi_clip:
                self._shift_midi(clip, semis)
            else:
                clip.pitch_coarse = max(-48, min(48, clip.pitch_coarse + semis))
        self._say('"%s" loop %s' % (track.name, self._clip_pitch(clip)), log=False)

    def _midi_shifted(self, clip):
        for i, (c, n) in enumerate(self._midi_shift):
            if c == clip:
                return i, n
        return None, 0

    def _shift_midi(self, clip, semis):
        notes = clip.get_notes_extended(0, 128, -10000.0, 100000.0)
        if not notes:
            return
        semis = max(semis, -min(n.pitch for n in notes))
        semis = min(semis, 127 - max(n.pitch for n in notes))
        for n in notes:
            n.pitch += semis
        clip.apply_note_modifications(notes)
        i, old = self._midi_shifted(clip)
        if i is not None:
            del self._midi_shift[i]
        self._midi_shift.append((clip, old + semis))
        del self._midi_shift[:-20]          # only recent clips are worth remembering

    def _clip_pitch(self, clip):
        semis = self._midi_shifted(clip)[1] if clip.is_midi_clip else clip.pitch_coarse
        return '%+d st' % semis if semis else 'original pitch'

    def _macro(self):
        track = self.song().view.selected_track
        for device in track.devices:
            if getattr(device, 'can_have_chains', False) and len(device.parameters) > 1:
                return track, device.parameters[1]      # 0 is the rack's on/off
        return track, None

    def _turn_macro(self, step):
        track, param = self._macro()
        if param is None:
            self._say('no rack on "%s" for the macro knob' % track.name, log=False)
            return
        _nudge(param, step)
        self._say('"%s" %s %s' % (track.name, param.name, _shown(param)), log=False)

    def _knob_value(self, role):
        """What the knob would change, as the panel shows it; None if nothing."""
        try:
            song = self.song()
            track = song.view.selected_track
            if role == 'tempo':
                return '%.2f BPM' % song.tempo
            if role == 'volume':
                return _shown(track.mixer_device.volume)
            if role in ('send_a', 'send_b'):
                sends = list(track.mixer_device.sends)
                i = 0 if role == 'send_a' else 1
                return _shown(sends[i]) if i < len(sends) else None
            if role == 'pitch':
                clip = self._pitch_clip()[1]
                return self._clip_pitch(clip) if clip is not None else None
            if role == 'macro':
                param = self._macro()[1]
                return '%s %s' % (param.name, _shown(param)) if param is not None else None
        except Exception:
            return None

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
            if abs(exact / song.tempo - 1.0) > 0.1:
                # the clip isn't as long as the presses were apart (Live
                # recorded something else): keep the tempo the presses gave
                self.log_message('FirstLoop: clip of %.2f beats, expected about %.2f; tempo kept at %.2f'
                                 % (old_len, loop_beats * take['tempo'] / song.tempo, song.tempo))
                k = song.tempo / take['tempo']
            elif abs(song.tempo - exact) > 0.001:
                song.tempo = max(20.0, min(999.0, exact))

            if clip.is_midi_clip:
                self._scale_midi(clip, k, loop_beats)
            else:
                self._scale_audio(clip, k, loop_beats)
            self._last = (take['track'], slot)
            self._first = (slot, clip)
            self._first_info = {'track': _name(take['track']), 'bars': take['bars'],
                                'tempo': round(song.tempo, 2)}
            if self._cfg['name_in_live']:
                self._mark_first(clip, take['bars'])
            self._say('%d-bar loop on "%s", %.2f BPM - redo pad to record it again'
                      % (take['bars'], take['track'].name, song.tempo))
        except Exception:
            self.log_message(traceback.format_exc())
            self._say('the loop was recorded but could not be fitted (details in Log.txt)')
        finally:
            self._take = None
            self._restore_settings()

    def _mark_first(self, clip, bars):
        # make the tempo-setting loop easy to spot in the session view
        try:
            # plain ASCII: the Maschine script fails on a clip name like '★'
            clip.name = '>> first loop (%d bars)' % bars
            clip.color = FIRST_LOOP_COLOR
        except Exception:
            self.log_message(traceback.format_exc())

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
        # Recorded audio is warped to the tempo it was recorded at. Re-warp it
        # so it keeps its own speed at the new tempo: markers move to k times
        # their beat. Live 12 ends the list with a "shadow" marker that can't
        # be moved, and a fresh recording often has no other marker after the
        # start, so a marker is added that pins the loop's end to where the
        # audio is at that moment. The loop stays warped whatever happens: an
        # unwarped clip can't loop, and plays once.
        try:
            if not clip.warping:
                clip.warping = True
            before = _markers(clip)
            for beat, _ in (reversed(before) if k > 1 else before):
                if beat <= 1e-6:
                    continue
                if beat == before[-1][0]:
                    continue            # the shadow marker; Live won't move it
                clip.move_warp_marker(beat, beat * (k - 1.0))
            self._pin_marker(clip, before[0], 60.0 / self.song().tempo, loop_beats)
            self.log_message('FirstLoop: warp markers (beat@seconds) %s -> %s'
                             % (_markers_text(before), _markers_text(_markers(clip))))
        except Exception:
            self.log_message(traceback.format_exc())
            self._say('audio loop not fitted to the new tempo; it may sound stretched (details in Log.txt)')
        self._set_loop(clip, loop_beats)

    def _pin_marker(self, clip, first, spb, loop_beats):
        # A marker at the loop's end, on the audio played at spb seconds a
        # beat from the first marker. Live's shadow marker sits 1/32 beat
        # after the last real marker and plays on at the tempo the audio was
        # recorded at, so the marker goes as near the loop's end as Live
        # allows: inside the audio ("sample time is out of range" past it).
        b0, s0 = first
        if any(abs(b - loop_beats) < 1e-3 for b, _ in _markers(clip)):
            return                      # the moved markers already put it there
        end = loop_beats
        audio = _audio_seconds(clip)
        if audio is not None:
            end = min(end, b0 + (audio - AUDIO_END_MARGIN - s0) / spb)
        for frac in (1.0, 0.999, 0.99, 0.95):
            beat = b0 + (end - b0) * frac
            try:
                clip.add_warp_marker(Live.Clip.WarpMarker(beat_time=beat, sample_time=s0 + (beat - b0) * spb))
                return
            except RuntimeError:
                self.log_message(traceback.format_exc())
        raise RuntimeError('no warp marker could be added')


def _launch_panel(live_pid):
    """Start panel.py with your own Python (Live's has no python.exe),
    detached from Live and told to close when Live's process ends. If a
    panel is already running, the new one hands it Live's process and exits."""
    import shutil
    import subprocess
    exe = shutil.which('pythonw') or shutil.which('python')
    if not exe:
        raise OSError('no pythonw.exe or python.exe on PATH')
    flags = 0x00000008 | 0x00000200 if os.name == 'nt' else 0   # detached, own process group
    subprocess.Popen([exe, os.path.join(S.HERE, 'panel.py'), '--live-pid', str(live_pid)],
                     cwd=S.HERE, close_fds=True, creationflags=flags)


def _name(obj):
    try:
        return obj.name
    except Exception:       # deleted in Live meanwhile
        return None


def _audio_seconds(clip):
    # how long the recorded audio is, or None if Live doesn't say
    try:
        if clip.sample_length > 0 and clip.sample_rate > 0:
            return float(clip.sample_length) / clip.sample_rate
    except Exception:
        pass
    return None


def _markers(clip):
    return sorted((m.beat_time, m.sample_time) for m in clip.warp_markers)


def _markers_text(markers):
    return ', '.join('%.3f@%.3fs' % m for m in markers)


def _attr(obj, name, default=None):
    try:
        return getattr(obj, name)
    except Exception:       # deleted in Live meanwhile
        return default


def _nudge(param, step):
    # a knob step moves a Live parameter 1/127 of its range
    span = param.max - param.min
    param.value = max(param.min, min(param.max, param.value + step * span / 127.0))


def _shown(param):
    # the value as Live shows it (-6.0 dB, 42 %, ...)
    try:
        return param.str_for_value(param.value)
    except Exception:
        return '%d%%' % round(100.0 * (param.value - param.min) / (param.max - param.min))


def _keys_text(keys):
    """['A1', 'A2', 'A3', 'A5', 'B1'] -> 'A1-3, A5, B1'"""
    runs = []
    for key in keys:
        bank, n = S.pad_key(key)
        if runs and runs[-1][0] == bank and n == runs[-1][2] + 1:
            runs[-1][2] = n
        else:
            runs.append([bank, n, n])
    return ', '.join('%s%d' % (b, x) if x == y else '%s%d-%d' % (b, x, y) for b, x, y in runs)


def _layer_name(name, others):
    """Name for a new layer copied from the track called name: Mic 2, Mic 3, ...
    others are the names of the other tracks in the set."""
    m = re.match(r'^(.*) (\d+)$', name)
    base = m.group(1) if m and m.group(1) in others else name
    used = [1]
    for other in others + [name]:
        if other == base:
            continue
        m = re.match(r'^%s (\d+)$' % re.escape(base), other)
        if m:
            used.append(int(m.group(1)))
    return '%s %d' % (base, max(used) + 1)
