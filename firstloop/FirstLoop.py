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

from . import pedal as P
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
PEDAL_TICK_MS = 10         # how often the Stream Deck Pedal and a take's start/end are checked
TEMPO_HOLD_SECS = 0.3      # how long the tempo is put back after switching Arrangement Record off and on
GRACE_BEATS = 1.0          # closing this soon after the end of a bar or loop ends it there
IN_STEP_BEATS = 0.005      # a finished loop this close to where it was recorded is in step
JUMP_WAIT_TICKS = 10       # after moving a loop into step, wait this long before checking it again
PREROLL_SECS = 0.3         # a loop that waits for the top starts recording this long before it
LIVE_LAG_SECS = 0.25       # Live acts on an unquantized fire within this (0.01-0.3 beats seen)
ON_GRID_BEATS = 0.05       # a top or loop end this close to a bar line is on it
# Live's launch quantization lines, coarsest first: a slot fired with one
# blinks in Live until the line
GRID = (('q_8_bars', 8), ('q_4_bars', 4), ('q_2_bars', 2), ('q_bar', 1))
# Live.Song.Quantization in order (a clip's own launch quantization is this
# index + 1, 0 being Global): the line spacing in bars or beats, None = none
QUANTIZATIONS = (('q_no_q', None), ('q_8_bars', 'b8'), ('q_4_bars', 'b4'), ('q_2_bars', 'b2'),
                 ('q_bar', 'b1'), ('q_half', 2.0), ('q_half_triplet', 4.0 / 3), ('q_quarter', 1.0),
                 ('q_quarter_triplet', 2.0 / 3), ('q_eighth', 0.5), ('q_eighth_triplet', 1.0 / 3),
                 ('q_sixtenth', 0.25), ('q_sixtenth_triplet', 1.0 / 6), ('q_thirtytwoth', 0.125))
JUMP_BEATS = 0.5           # the song position moving this much more or less than it plays is a jump
RELAUNCH_OFF_BEATS = 0.05  # a relaunched loop further than this out of step is moved into step


def create_instance(c_instance):
    return FirstLoop(c_instance)


class FirstLoop(ControlSurface):

    def __init__(self, c_instance):
        ControlSurface.__init__(self, c_instance)
        self._take = None
        self._saved = None
        self._last = None      # (track, slot) of the last finished loop, for redo
        self._last_mode = 'top'  # how it started: 'top' (of the first loop) or 'now' (at the press)
        self._first = None     # (slot, clip) of the loop that set the tempo
        self._first_info = None  # its track name and bar count, for the panel
        self._held_tempo = None  # (BPM, until): put back after Arrangement Record goes off and on
        # where each finished loop sits in time, so a relaunch starts in step:
        # dicts of slot, clip and, once measured, ref (a beat on FirstLoop's
        # own clock, song time + _shift), pos (where the clip played then),
        # loop_start and length
        self._phases = []
        self._shift = 0.0       # FirstLoop's clock - song time
        self._rebase = False    # the song position jumped or stopped: set _shift again
        self._clock = None      # (wall time, song time) at the last tick, to see a jump
        self._message = ''
        self._polling = True
        self._poll_failed = False
        self._status_written = (None, 0.0)
        self._restart_needed = False
        self._last_press = None  # the last pad Live got from the MPD218, for the panel
        self._last_turn = None   # the last knob turned, for the panel
        self._last_pedal = None  # the last pedal pressed, for the panel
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
        self._actions = actions = {'loop': self._on_press, 'loop_now': self._on_press_now, 'redo': self._on_redo,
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
        self._pedal = P.Pedal()
        self._pedal_failed = False
        self._pedal_timer = None
        try:
            # schedule_message ticks every 100 ms, too coarse to start and
            # close a loop on; Live's own timer is finer. It reads the pedal
            # and starts and ends takes on the top of the loop or a bar.
            self._pedal_timer = Live.Base.Timer(callback=self._tick, interval=PEDAL_TICK_MS, repeat=True)
            self._pedal_timer.start()
        except Exception:
            self.log_message(traceback.format_exc())
            self._say('no fine timer: the Stream Deck Pedal and later loops won\'t work (details in Log.txt)')

    def disconnect(self):
        self._polling = False
        try:
            if self._pedal_timer is not None:
                self._pedal_timer.stop()
            self._pedal.close()
        except Exception:
            pass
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
        for role, label in (('loop', 'loop'), ('loop_now', 'loop now'), ('redo', 'redo'),
                            ('save_section', 'save section')):
            pads = self._pads_for(role)
            if pads:
                parts.append('%s %s' % (_keys_text(pads), label))
        if self._section_pads:
            parts.append('%s sections' % _keys_text(self._section_pads))
        others = [p for p, r in self._cfg['pads'].items() if r not in S.LOOPING_ROLES]
        if others:
            parts.append('%s helpers' % _keys_text(sorted(others, key=S.sort_key)))
        pedals = ['%s pedal %s' % (S.PEDAL_NAMES[k], S.ROLE_NAMES[r].lower())
                  for k, r in sorted(self._cfg['pedals'].items())]
        return ', '.join(parts + pedals) or 'no pads set up'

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

    def _tick(self):
        try:
            self._tempo_tick()
        except Exception:
            self._held_tempo = None
            self.log_message(traceback.format_exc())
        self._pedal_tick()
        try:
            self._take_tick()
        except Exception as e:
            self.log_message(traceback.format_exc())
            self._say('error: %s (details in Log.txt)' % e)
            self._take = None
            self._restore_settings()
        try:
            self._phase_tick()
        except Exception:
            self.log_message(traceback.format_exc())
            self._phases = []       # forget them rather than fail every 10 ms

    # ---------------------------------------------------- relaunch in step --
    # Live starts a launched clip from its start marker on the launch
    # quantization line, so a loop two or four loops long started again
    # lines up only if that line happens to be where it began. FirstLoop
    # notes where each loop sits in time once it is finished and in step,
    # and when one blinks to start again, puts its start marker where the
    # loop would be on that line had it never stopped.

    def _remember(self, slot, first=False, delay=0.0):
        if first:                   # a new first loop: a new tempo and bar 1
            self._phases, self._shift, self._rebase = [], 0.0, False
        clip = slot.clip
        self._phases = [e for e in self._phases if e['slot'] != slot]
        self._phases.append({'slot': slot, 'clip': clip, 'due': time.time() + delay})

    def _phase_tick(self):
        song = self.song()
        now, wall, playing = song.current_song_time, time.time(), song.is_playing
        if not playing:
            self._rebase = True     # everything stops: the next launch sets the clock
        elif self._clock is not None:
            last_wall, last_now = self._clock
            if abs(now - last_now - (wall - last_wall) * song.tempo / 60.0) > JUMP_BEATS:
                self._rebase = True
        self._clock = (wall, now) if playing else None
        if not self._phases or not self._cfg['relaunch_in_step']:
            return
        take_slot = self._take['slot'] if self._take is not None else None
        live = []
        for e in self._phases:
            try:
                slot = e['slot']
                if not (slot.has_clip and slot.clip == e['clip']):
                    continue        # deleted, or another recording in its place
                clip = slot.clip
                if 'ref' in e and clip.loop_end - clip.loop_start != e['length']:
                    continue        # its loop was changed: no longer what was measured
                live.append(e)
                if 'ref' not in e:
                    if wall >= e['due'] and playing and clip.is_playing and slot != take_slot:
                        e.update(ref=now + self._shift, pos=clip.playing_position,
                                 loop_start=clip.loop_start, length=clip.loop_end - clip.loop_start,
                                 was_playing=True)
            except Exception:
                continue            # gone with another set
        self._phases = live
        ready = [e for e in live if 'ref' in e and e['slot'] != take_slot]
        if self._rebase and playing:
            self._rebase_from_playing(ready, now)
        for e in ready:
            self._phase_one(e, now, playing)

    def _want(self, e, beat):
        # where the loop plays at song beat `beat`, had it never stopped
        return e['loop_start'] + (e['pos'] - e['loop_start'] + beat + self._shift - e['ref']) % e['length']

    def _rebase_from_playing(self, ready, now):
        # the song position jumped: the longest loop still playing says
        # where FirstLoop's clock is now
        on = [e for e in ready if e['clip'].is_playing]
        if not on:
            return
        e = max(on, key=lambda x: x['length'])
        self._set_shift(e['ref'] - e['pos'] + e['clip'].playing_position - now, e['length'])

    def _set_shift(self, shift, length):
        # any whole number of the loop's length off is as good for that loop;
        # the one nearest the old clock keeps the longer loops where they were
        self._shift = shift + round((self._shift - shift) / length) * length
        self._rebase = False

    def _phase_one(self, e, now, playing):
        slot, clip = e['slot'], e['clip']
        if playing and _attr(slot, 'is_triggered', False):
            if 'line' not in e:
                e['line'] = self._launch_line(clip, now)
            line = e['line']
            if line is not None:
                if self._rebase:
                    # nothing playing to go by: this loop starts from its
                    # start, and the others follow it
                    self._set_shift(e['ref'] - e['pos'] + e['loop_start'] - line, e['length'])
                want = self._want(e, line)
                if abs(clip.start_marker - want) > 1e-6:
                    clip.start_marker = want
                    self.log_message('FirstLoop: "%s" starts again at clip beat %.3f on beat %.3f, in step'
                                     % (_name(_attr(slot, 'canonical_parent', None)), want, line))
        else:
            e.pop('line', None)
        on = playing and clip.is_playing
        if on and not e.get('was_playing') and not _attr(slot, 'is_triggered', False):
            # just started: unquantized, or Live started it off the line
            if self._rebase:
                self._rebase_from_playing([e], now)
            off = self._want(e, now) - clip.playing_position
            off = (off + e['length'] / 2.0) % e['length'] - e['length'] / 2.0
            if abs(off) > RELAUNCH_OFF_BEATS:
                clip.move_playing_pos(off)
                self.log_message('FirstLoop: moved a relaunched loop %.3f beats into step' % off)
        e['was_playing'] = on

    def _launch_line(self, clip, now):
        # the song beat Live starts a clip launched now on, or None if at once
        song = self.song()
        q = _attr(clip, 'launch_quantization', 0)
        try:
            q = int(q)
        except (TypeError, ValueError):
            q = 0
        if q > 0:
            i = q - 1
        else:
            g = song.clip_trigger_quantization
            names = [n for n, _ in QUANTIZATIONS]
            try:
                i = int(g)
            except (TypeError, ValueError):
                i = names.index(str(g)) if str(g) in names else 0
        if not 0 <= i < len(QUANTIZATIONS):
            return None
        size = QUANTIZATIONS[i][1]
        if size is None:
            return None
        if isinstance(size, str):
            size = int(size[1:]) * self._beats_per_bar()
        return (math.floor(now / size + 1e-9) + 1) * size

    # ------------------------------------------------------------- tempo --
    def _hold_tempo(self):
        # Switching Arrangement Record off makes Live play the arrangement's
        # tempo lane, and that may have an old tempo where the song is now
        # (Live 12.4: the tempo jumped back to the set's tempo from before
        # the first loop). Live applies it a moment later, so setting the
        # tempo in the same tick doesn't stick; it is put back on the next
        # ticks instead. Call before switching Arrangement Record off.
        self._held_tempo = (self.song().tempo, time.time() + TEMPO_HOLD_SECS)

    def _tempo_tick(self):
        if self._held_tempo is None:
            return
        bpm, until = self._held_tempo
        if time.time() > until:
            self._held_tempo = None
            return
        song = self.song()
        if abs(song.tempo - bpm) > 1e-3:
            song.tempo = bpm

    def _set_tempo(self, bpm):
        # FirstLoop's own tempo changes: one made while the tempo is held
        # becomes the held tempo, so it isn't undone
        song = self.song()
        song.tempo = max(20.0, min(999.0, bpm))
        if self._held_tempo is not None:
            self._held_tempo = (song.tempo, self._held_tempo[1])

    def _pedal_tick(self):
        try:
            pressed = self._pedal.poll()
        except Exception:
            if not self._pedal_failed:      # log once, not every 10 ms
                self._pedal_failed = True
                self.log_message(traceback.format_exc())
            return
        for n in pressed:
            key = 'P%d' % n
            role = self._cfg['pedals'].get(key)
            if not role:
                continue
            count = self._last_pedal['count'] + 1 if self._last_pedal else 1
            self._last_pedal = {'pedal': key, 'count': count}
            listener = self._actions[role]
            listener(127)
            listener(0)
            try:
                self._write_status()
            except Exception:
                pass            # the poll reports it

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
            if 'start_at' in take:
                return False            # waiting for the top: nothing fired yet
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
        elif 'start_at' in take:
            state = 'waiting'
        elif 'end_at' in take and 'closed_at' not in take:
            state = 'closing'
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
            'pedals': dict(self._cfg['pedals']),
            'pedal_connected': self._pedal.connected,
            'pedal_press': self._last_pedal,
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

    def _save_settings(self, first=True):
        # FirstLoop starts and ends takes itself, so Live's launch
        # quantization is off while it does; the first loop also records
        # unquantized, as its length sets the tempo
        song = self.song()
        if self._saved is None:     # keep the user's own values across a redo
            self._saved = (song.clip_trigger_quantization, song.midi_recording_quantization)
        song.clip_trigger_quantization = Live.Song.Quantization.q_no_q
        if first:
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
    def _on_press_now(self, value):
        self._on_press(value, 'now')

    def _on_press(self, value, mode='top'):
        # mode: how a later loop starts. 'top': on the first loop's next
        # top, ending after whole loops; 'now': at the press, ending on a
        # bar. The first loop always starts at the press.
        if not value:
            return
        try:
            take = self._take
            if take is not None and 'end_at' in take and 'closed_at' not in take:
                self._say('closing "%s" %s' % (take['track'].name, self._closing_text(take)))
                return
            if take is not None and 'closed_at' in take:
                if time.time() - take['closed_at'] < 2.0:
                    return              # still fitting the last loop
                self._take = None       # stuck: forget it and start fresh
                self._restore_settings()
            self._drop_gone_take()      # deleted in Live: this press records again
            if self._take is None:
                self._start(layer=self._cfg['new_track_for_layers'], mode=mode)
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
                self._start(track, mode=gone.get('mode', 'top'))
                return
            if take is not None:
                if 'closed_at' in take:
                    return              # still fitting the loop; a moment later redo works
                # redo while recording: throw this take away and start over
                self._take = None
                if 'start_at' not in take:
                    self._throw_away(take['slot'])
                else:
                    self._unblink(take)
                self._start(take['track'], set_tempo=take['set_tempo'], mode=take['mode'])
            elif self._last is not None:
                track, slot = self._last
                self._last = None
                if slot.has_clip:
                    slot.delete_clip()   # if this was the first loop, the next one sets the tempo again
                self._start(track, slot, mode=self._last_mode)
            else:
                self._say('no loop to redo')
        except Exception as e:
            self.log_message(traceback.format_exc())
            self._say('error: %s (details in Log.txt)' % e)
            self._take = None
            self._restore_settings()

    def _start(self, track=None, slot=None, set_tempo=None, layer=False, mode='top'):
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
        self._save_settings(first=set_tempo)    # FirstLoop starts and ends the take itself
        note = ''
        top = None
        if not set_tempo and mode == 'top':
            top = self._next_top()
            if top is None:
                mode, note = 'now', ' (the first loop isn\'t playing, so from now)'
        take = {
            'set_tempo': set_tempo,
            'mode': 'now' if set_tempo else mode,
            'track': track,
            'slot': slot,
            'tempo': song.tempo,
            'top': top[0] if top else None,     # song beat of the top it starts on
            'cycle': top[1] if top else None,   # the first loop's length in beats
        }
        self._take = take
        if top is not None and top[0] - song.current_song_time > self._tick_beats():
            if armed_now:
                track.arm = True    # armed now, so the input is heard; fired on the top
            # The slot is fired on Live's launch quantization line at the
            # top, so Live blinks it while it waits. Audio: Live starts the
            # take on that line, exactly on the top. MIDI: FirstLoop fires
            # it again a moment before, so a hit on the top (or a little
            # early) is in the take; the loop still starts on the top.
            take['top'] = self._bar_line(top[0], top[0])
            take['midi'] = bool(_attr(track, 'has_midi_input', False))
            take['start_at'] = take['top'] - (self._beats(PREROLL_SECS) if take['midi'] else 0.0)
            self._blink_start(take)
            self._say('"%s" records from the top of the loop, in %.1f s - press again to cancel'
                      % (track.name, (top[0] - song.current_song_time) * 60.0 / song.tempo))
            return
        self._launch(take, armed_now)
        if set_tempo:
            self._say('recording the first loop on "%s" - press again to close it and set the tempo' % track.name)
        elif take['mode'] == 'top':
            self._say('recording on "%s" from the top - press again to close it (ends after whole loops)' % track.name)
        else:
            self._say('recording on "%s" - press again to close it (ends on a bar)%s' % (track.name, note))

    def _launch(self, take, armed_now):
        song = self.song()
        track, slot = take['track'], take['slot']
        # With Arrangement Record on, Live doesn't start recording at once on
        # a track armed in the same moment: the press does nothing (seen in
        # Live 12.4). Arrangement Record is off while arming and launching,
        # and on again straight after: that records, and the arrangement
        # keeps it.
        around = armed_now and bool(getattr(song, 'record_mode', False))
        if around:
            self._hold_tempo()
            song.record_mode = False
        try:
            if armed_now:
                track.arm = True
            slot.fire()
        finally:
            if around:
                song.record_mode = True
        self._started(take, song.current_song_time)

    def _started(self, take, beat):
        song = self.song()
        take['start_beat'] = beat
        take['start_wall'] = time.time()
        take['was_playing'] = song.is_playing

    def _tick_beats(self):
        return self._beats(PEDAL_TICK_MS / 1000.0)

    def _beats(self, secs):
        return secs * self.song().tempo / 60.0

    def _bar_line(self, beat, default=None):
        # the bar line this beat is on (within ON_GRID_BEATS), else default
        bpb = self._beats_per_bar()
        line = round(beat / bpb) * bpb
        return line if abs(line - beat) <= ON_GRID_BEATS else default

    def _blink(self, take, ok, key='blink_start'):
        """Fire the take's slot on the coarsest launch quantization whose
        next line ok(line) accepts, so Live blinks it until then; the line
        goes in take[key]. Returns the line, or None if none fits yet (a
        later tick tries again)."""
        song = self.song()
        if key in take or not song.is_playing:
            return None
        bpb = self._beats_per_bar()
        now = song.current_song_time
        for name, bars in GRID:
            size = bars * bpb
            line = (math.floor(now / size + 1e-9) + 1) * size
            if ok(line):
                song.clip_trigger_quantization = getattr(Live.Song.Quantization, name)
                try:
                    take['slot'].fire()
                finally:
                    song.clip_trigger_quantization = Live.Song.Quantization.q_no_q
                take[key] = line
                return line
        return None

    def _next_top(self):
        """(song beat, loop length in beats) of the first loop's next top;
        only a top this very tick counts as now. None if the first loop
        isn't playing. A press just after a top waits for the next one:
        starting at once would miss what was played since the top, and
        the loop jumped about half a beat as it closed (seen in Live 12.4)."""
        if not self._first_exists():
            return None
        slot, clip = self._first
        if not _attr(clip, 'is_playing', False):
            return None
        length = clip.loop_end - clip.loop_start
        if length <= 0:
            return None
        now = self.song().current_song_time
        into = (clip.playing_position - clip.loop_start) % length
        if into <= self._tick_beats() * 0.5:
            return now - into, length
        return now + length - into, length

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

        if 'start_at' in take:
            # still waiting for the top: only the blinking launch to undo
            self._take = None
            self._unblink(take)
            self._restore_settings()
            self._say('cancelled - it had not started yet')
            return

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
            self._say('cancelled - Live had not started recording yet (a count-in?)')
            return

        if not take['set_tempo']:
            self._close_later_loop(take)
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
        self._set_tempo(tempo)          # after the jump, so Arrangement Record keeps it
        take['tries'] = 0
        self._later(1, self._finish)
        self._say('%d bars at %.2f BPM' % (bars, tempo))

    def _close_later_loop(self, take):
        # The tempo is set: the loop becomes whole loops of the first loop
        # (started on its top) or whole bars (started at the press), counted
        # from where it started. It records on to the end of the one you're
        # in, or ends on the one just passed if you close within a beat of it.
        song = self.song()
        now = song.current_song_time
        anchor = take['start_beat']
        if take['top'] is not None and take['top'] > anchor:
            anchor = take['top']        # fired a moment before the top: the loop starts on it
        unit = take['cycle'] if take['mode'] == 'top' and take['cycle'] else self._beats_per_bar()
        count = _whole(now - anchor, unit)
        take['anchor'] = anchor
        take['units'] = count
        take['loop_beats'] = count * unit
        end = anchor + count * unit
        # On a bar line (a loop from the top, with bar 1 moved), Live ends
        # the take itself on its launch quantization line, exactly there,
        # and blinks it until then. Else FirstLoop ends it, a moment after
        # the end on a MIDI track, so a hit on the end (a little late) is in
        # the take and joins the start of the loop.
        line = self._bar_line(end)
        take['end_at'] = end if line is None else line
        take['on_grid'] = line is not None and take['mode'] == 'top'
        tail = 0.0
        if not take['on_grid'] and _attr(take['track'], 'has_midi_input', False):
            tail = self._beats(self._cfg['seam_ms'] / 1000.0)
        take['stop_at'] = take['end_at'] + tail
        if now >= take['stop_at'] - 1e-6 or not song.is_playing:
            self._end_take(take)
        else:
            self._blink_stop(take)
            self._say('closing "%s" %s' % (take['track'].name, self._closing_text(take)))

    def _blink_start(self, take):
        # Live blinks the empty slot until its line: the top itself if a
        # line is there with none before it, else a line after the top (the
        # early fire comes first). Any line before the top would start the
        # take there, so until that line has passed nothing blinks.
        top, late = take['top'], take['start_at'] + self._beats(LIVE_LAG_SECS) - 1e-6
        if self._blink(take, lambda line: abs(line - top) < 1e-6) is not None:
            take['live_starts'] = not take['midi']
        elif take['midi'] or self._bar_line(top) is None:
            # FirstLoop fires it itself: any line after that will do
            self._blink(take, lambda line: line >= late)
        # else audio, with the top on a bar line: wait for a line on the top,
        # so Live starts it exactly there

    def _blink_stop(self, take):
        # Live blinks the recording clip until it ends: on the loop's end
        # (Live ends it there), else on a line after FirstLoop ends it
        slot = take['slot']
        if not (slot.has_clip and slot.clip.is_recording):
            return
        if take['on_grid']:
            end = take['end_at']
            if self._blink(take, lambda line: abs(line - end) < 1e-6, 'blink_stop') is not None:
                take['live_stops'] = True
        else:
            late = take['stop_at'] + self._beats(LIVE_LAG_SECS)
            self._blink(take, lambda line: line >= late, 'blink_stop')

    def _closing_text(self, take):
        song = self.song()
        left = max(0.0, (take['end_at'] - song.current_song_time) * 60.0 / song.tempo)
        what = 'loop' if take['mode'] == 'top' else 'bar'
        return 'at the end of the %s, in %.1f s' % (what, left)

    def _take_tick(self):
        # every 10 ms: start a take on the top, end it on its last bar or
        # loop, then put the loop in step with where it was recorded
        take = self._take
        if take is None:
            return
        song = self.song()
        now = song.current_song_time
        if 'start_at' in take:
            slot = take['slot']
            if take.get('live_starts') and song.is_playing:
                if now < take['top']:
                    return
                if not (slot.has_clip and slot.clip.is_recording):
                    if now < take['top'] + self._beats(LIVE_LAG_SECS):
                        return          # Live starts it on its line: a moment more
                    self.log_message('FirstLoop: Live did not start "%s" on the top; starting it now'
                                     % take['track'].name)
                    self._launch(take, armed_now=False)
                else:
                    self._started(take, take['top'])
                del take['start_at']
            elif now >= take['start_at'] - self._tick_beats() or not song.is_playing:
                del take['start_at']
                self._launch(take, armed_now=False)
            else:
                self._blink_start(take)
                return
            self._say('recording on "%s" from the top - press again to close it (ends after whole loops)'
                      % take['track'].name)
            return
        if 'closed_at' not in take:
            self._note_origin(take, now)
        if 'end_at' not in take:
            return
        if 'closed_at' not in take:
            if take.get('live_stops') and song.is_playing:
                if now >= take['end_at']:
                    self._end_take(take, fire=False)    # Live ends it on the line
            elif now >= take['stop_at'] or not song.is_playing:
                self._end_take(take)
            else:
                self._blink_stop(take)
            return
        if 'finishing' in take:
            self._finish_later_loop(take)

    def _note_origin(self, take, now):
        # Where the recording really starts, in song time: Live starts it a
        # little after the fire (0.01-0.3 beats in Live 12). The recording
        # clip's position says so; the median of the last few readings.
        slot = take['slot']
        if take['set_tempo'] or now - take.get('start_beat', now) < 0.25:
            return
        if not (slot.has_clip and slot.clip.is_recording):
            return
        seen = take.setdefault('origins', [])
        seen.append(now - _attr(slot.clip, 'playing_position', 0.0))
        del seen[:-15]

    def _end_take(self, take, fire=True):
        take['closed_at'] = time.time()
        take['finishing'] = 0
        if fire:
            take['slot'].fire()         # ends the recording now (launch quantization is off)

    def _finish_later_loop(self, take):
        slot = take['slot']
        if not slot.has_clip:
            self._take = None
            self._restore_settings()
            self._say('the loop being recorded was deleted - press loop to record again')
            return
        clip = slot.clip
        if 'align' in take:
            self._align(take, clip)
            return
        if clip.is_recording:
            take['finishing'] += 1
            if take.get('live_stops') and take['finishing'] == 20:
                # Live should have ended it on the line 0.2 s ago
                self.log_message('FirstLoop: Live did not end "%s" on the line; ending it now' % take['track'].name)
                slot.fire()
            if take['finishing'] > 300:  # 3 s
                self._take = None
                self._restore_settings()
                self._say('the clip did not finish recording; left as it is')
            return
        # Live plays the clip on from its start, in step with where it was
        # recorded (seen in Live 12.4). Its loop becomes the whole bars or
        # loops from the anchor; _align then moves it back into step if the
        # loop is shorter than the recording (a late close).
        seen = sorted(take.get('origins') or [take['start_beat']])
        origin = seen[len(seen) // 2]
        start = max(0.0, take['anchor'] - origin)
        length = take['loop_beats']
        if clip.is_midi_clip:
            try:
                self._settle_midi(take, clip, start, length, origin)
                return
            except Exception:
                self.log_message(traceback.format_exc())
        _place_loop(clip, start, length, start)
        take['align'] = {'origin': origin, 'start': start, 'wait': 3, 'jumps': 0}

    def _settle_midi(self, take, clip, start, length, origin):
        # Live plays a take on from the clip's beginning as it ends (seen in
        # Live 12.4), which is in step only if the recording began exactly
        # a loop (or whole loops) before it ended. It began a little early
        # on a Loop (from the top) and ended a little late on a Loop now, so
        # the notes go round the loop to where Live plays them: the loop
        # becomes clip beats 0 to its length, and plays in step at once.
        recorded = clip.loop_end            # the take's length, before the loop is set
        if self._cfg['seam_ms'] > 0:
            joined = _join_seam(clip, start, length, self._beats(self._cfg['seam_ms'] / 1000.0))
            if joined:
                self.log_message('FirstLoop: joined %d note%s at the ends of "%s"'
                                 % (joined, 's' if joined != 1 else '', take['track'].name))
        # what was played before the loop's start or after its end isn't in
        # the loop (the seam has those near it); the rest goes round
        notes = clip.get_notes_extended(0, 128, -10000.0, 100000.0)
        outside = [n.note_id for n in notes if not start - 1e-6 <= n.start_time < start + length - 1e-6]
        if outside:
            clip.remove_notes_by_id(outside)
            notes = clip.get_notes_extended(0, 128, -10000.0, 100000.0)
        for n in notes:
            n.start_time = _round_loop(n.start_time - recorded, length)
        clip.apply_note_modifications(notes)
        top = _round_loop(start - recorded, length)     # where the loop's start went
        _place_loop(clip, 0.0, length, top)
        # Live plays clip beat 0 where the take ended: origin + recorded
        take['align'] = {'origin': origin + recorded, 'start': 0.0, 'wait': 3, 'jumps': 0}

    def _align(self, take, clip):
        # Live's clip position plays in the same song time we read it in, so
        # the audio recorded at song time t plays again at t (whole loops on)
        a = take['align']
        if a['wait'] > 0:
            a['wait'] -= 1
            return
        song = self.song()
        length = take['loop_beats']
        if clip.is_playing and a['jumps'] < 3:
            want = a['start'] + (song.current_song_time - a['origin'] - a['start']) % length
            off = (want - clip.playing_position + length / 2.0) % length - length / 2.0
            if abs(off) > IN_STEP_BEATS:
                try:
                    clip.move_playing_pos(off)      # unquantized
                except Exception:
                    self.log_message(traceback.format_exc())
                    a['jumps'] = 3
                    return
                a['jumps'] += 1
                a['wait'] = JUMP_WAIT_TICKS
                self.log_message('FirstLoop: moved "%s" %.3f beats into step' % (take['track'].name, off))
                return
        self._take = None
        self._last = (take['track'], take['slot'])
        self._last_mode = take['mode']
        self._restore_settings()
        self._remember(take['slot'])
        what = ('%d x the loop' % take['units'] if take['mode'] == 'top'
                else '%d bar%s' % (take['units'], 's' if take['units'] != 1 else ''))
        self._say('%s on "%s" - redo pad to record it again' % (what, take['track'].name))

    def _keep_arranging(self):
        # Moving the song position stops Arrangement Record from keeping
        # anything after it, though its button stays lit (seen in Live 12.4);
        # switching it off and on again records on from the new bar 1. The
        # arrangement then skips the bit of a bar the jump skipped.
        song = self.song()
        try:
            self._hold_tempo()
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

    def _unblink(self, take):
        # a take that waited for the top but never started: cancel the
        # launch Live is blinking for, if there is one
        if 'blink_start' in take and not take['slot'].has_clip:
            self._cancel_launch(take['track'], take['slot'])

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
        self._set_tempo(self._first_info['tempo'])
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
        self._set_tempo(song.tempo + step * TEMPO_STEP)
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
                self._set_tempo(exact)

            if clip.is_midi_clip:
                self._scale_midi(clip, k, loop_beats)
            else:
                self._scale_audio(clip, k, loop_beats)
            self._last = (take['track'], slot)
            self._first = (slot, clip)
            self._remember(slot, first=True, delay=0.2)   # once Live plays it fitted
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


def _whole(beats, unit):
    """How many units long a loop of `beats` is: up to the end of the unit
    it's in, or the one just passed if it's less than GRACE_BEATS into the
    next. At least one."""
    done = int(math.floor(beats / unit + 1e-9))
    if done >= 1 and beats - done * unit <= GRACE_BEATS:
        return done
    return done + 1


def _round_loop(beat, length):
    # beat, a whole number of loops on or back, into 0 <= beat < length
    beat = beat % length
    return 0.0 if length - beat < 1e-6 or beat < 1e-9 else beat


def _join_seam(clip, start, length, window):
    """Notes hit at a loop's start and end are the same hit, a loop apart:
    every note within `window` beats of the start (before or after it) or
    of the end (wrapped round to the start) joins the others of its pitch
    as one note, on the earliest of them but not before the start, as loud
    as the loudest. Notes before the start or past the end would otherwise
    not play; one hit at both ends would play twice. Returns how many notes
    were joined (each kept one, and each one removed)."""
    if window <= 0 or length <= 4 * window:
        return 0
    end = start + length
    notes = clip.get_notes_extended(0, 128, -10000.0, 100000.0)
    by_pitch = {}
    for n in notes:
        t = n.start_time
        if start - window <= t < start + window:
            at = t
        elif end - window <= t < end + window:
            at = t - length             # a loop later: the same spot as the start
        else:
            continue
        by_pitch.setdefault(n.pitch, []).append((at, n))
    moves, drop = {}, []                # note_id: (start, velocity)
    for group in by_pitch.values():
        group.sort(key=lambda g: g[0])
        at, keep = group[0]
        at = max(start, at)
        loudest = max(getattr(n, 'velocity', 0) for _, n in group)
        if abs(keep.start_time - at) > 1e-9 or len(group) > 1:
            moves[keep.note_id] = (at, loudest)
        drop += [n.note_id for _, n in group[1:]]
    if not moves:
        return 0
    if drop:            # first, so a moved note never lands on one still there
        clip.remove_notes_by_id(drop)
    notes = clip.get_notes_extended(0, 128, -10000.0, 100000.0)
    for n in notes:
        if n.note_id in moves:
            n.start_time, velocity = moves[n.note_id]
            n.velocity = max(getattr(n, 'velocity', 0), velocity)
            n.duration = min(n.duration, length)
    clip.apply_note_modifications(notes)
    return len(moves) + len(drop)


def _place_loop(clip, start, length, play_at):
    # in an order Live accepts: the loop's end may need to grow before its
    # start moves, and the start marker must stay inside the clip
    end = start + length
    if clip.loop_end < end:
        clip.end_marker = end
        clip.loop_end = end
    clip.loop_start = start
    clip.loop_end = end
    clip.end_marker = end
    clip.start_marker = play_at
    clip.looping = True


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
