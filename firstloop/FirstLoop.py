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
UNDO_LEAD_SECS = 0.12      # the tempo undo launches loops on a line this far ahead (0.08 s: Live played the old start)
UNDO_CHECK_SECS = 0.35     # this long after, they should play where they belong (a move takes audio 0.25 s)
JUMP_WAIT_TICKS = 10       # after moving a loop into step, wait this long before checking it again
PREROLL_SECS = 0.3         # a MIDI loop that waits for the top starts this long before it, if no line fits
PREROLL_MIN_SECS = 0.1     # it starts on a beat (or 1/8, 1/16) line at least this long before the top
LINE_MARGIN_SECS = 0.06    # Live makes a launch line if fired this long before it (0.05 s seen in Live 12.4)
AIM_SECS = 0.35            # how long before a MIDI take ends its loop start is set (see _aim) ...
AIM_MIN_SECS = 0.25        # ... and at least (Live 12.4 took no notice 0.07-0.15 s before)
QUIET_SECS = 0.7           # a playing clip's start marker moves unheard with no notes for this long
EARLY_TICKS = 20           # how often a recording MIDI take is checked for hits just before the top
LIVE_LAG_SECS = 0.25       # Live acts on an unquantized fire within this (0.01-0.3 beats seen)
ON_GRID_BEATS = 0.05       # a top or loop end this close to a bar line is on it
# Live's launch quantization lines, coarsest first: a slot fired with one
# blinks in Live until the line
GRID = (('q_8_bars', 8), ('q_4_bars', 4), ('q_2_bars', 2), ('q_bar', 1))
# the finer lines a MIDI take starts on (before the top) and, off the bar
# lines or closed late, ends on: name, beats
FINE_GRID = (('q_quarter', 1.0), ('q_eight', 0.5), ('q_sixtenth', 0.25))
# Live.Song.Quantization in order (a clip's own launch quantization is this
# index + 1, 0 being Global): the line spacing in bars or beats, None = none
QUANTIZATIONS = (('q_no_q', None), ('q_8_bars', 'b8'), ('q_4_bars', 'b4'), ('q_2_bars', 'b2'),
                 ('q_bar', 'b1'), ('q_half', 2.0), ('q_half_triplet', 4.0 / 3), ('q_quarter', 1.0),
                 ('q_quarter_triplet', 2.0 / 3), ('q_eight', 0.5), ('q_eight_triplet', 1.0 / 3),
                 ('q_sixtenth', 0.25), ('q_sixtenth_triplet', 1.0 / 6), ('q_thirtytwoth', 0.125))
JUMP_BEATS = 0.5           # the song position moving this much more or less than it plays is a jump
SAME_TEMPO = 0.01          # BPM; tempos this close are the same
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
        # the first loop's tempo and length (dicts of tempo, bars and beats):
        # as it is now, and what the tempo undo pad changes to
        self._fits = None
        self._played_secs = 0.0  # how long the first loop was as played
        self._older_clips = []   # clips from before it: their tempo is the old one
        self._undoing = False    # the tempo undo waits for a launch line far enough ahead
        self._refitted = []      # playing loops it launched again, still to check
        self._held_tempo = None  # (BPM, until): put back after Arrangement Record goes off and on
        # where each finished loop sits in time, so a relaunch starts in step:
        # dicts of slot, clip and, once measured, ref (a beat on FirstLoop's
        # own clock, song time + _shift), pos (where the clip played then),
        # loop_start and length
        self._markers = []          # late-closed MIDI loops whose start marker is still to move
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
                   'tempo_reset': self._pressed(self._on_tempo_reset),
                   'tempo_undo': self._pressed(self._on_tempo_undo)}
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
            self._marker_tick()
        except Exception:
            self.log_message(traceback.format_exc())
            self._markers = []
        try:
            self._undo_tick()
            self._refitted_tick()
        except Exception as e:
            self.log_message(traceback.format_exc())
            self._say('error: %s (details in Log.txt)' % e)
            self._undoing, self._refitted = False, []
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
        if self._refitting(clip):
            return                      # the tempo undo launched it, in step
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
            'tempo_undo': self._undo_fit(),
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
            self._copy_markers(list(song.scenes).index(scene))
            scene.name = 'Section %d' % n
            self._say('saved what is playing as section %d (pad %s)' % (n, self._section_pads[n - 1]))
        except Exception as e:
            self.log_message(traceback.format_exc())
            self._say('error: %s (details in Log.txt)' % e)

    def _copy_markers(self, i):
        # a loop whose start marker is still to go back was copied with it:
        # the copy's goes back too, so the section starts from the loop's start
        for m in list(self._markers):
            for track in self.song().tracks:
                slots = list(track.clip_slots)
                if m['slot'] in slots and i < len(slots) and slots[i] != m['slot'] and slots[i].has_clip:
                    clip = slots[i].clip
                    if abs(clip.start_marker - m['clip'].start_marker) < 1e-6:
                        self._markers.append(dict(m, slot=slots[i], clip=clip))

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
            # take on that line, exactly on the top. MIDI: FirstLoop moves
            # the launch up to a beat line before the top, so a hit on the
            # top (or a little early) is in the take; the loop still starts
            # on the top, on the clip's own grid.
            take['top'] = self._bar_line(top[0], top[0])
            take['midi'] = bool(_attr(track, 'has_midi_input', False))
            take['start_at'] = take['top']
            if take['midi']:
                self._pick_preroll(take)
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

    def _pick_preroll(self, take):
        # the line before the top a MIDI take starts on, or None (too close
        # to the top, or no top on a line): FirstLoop then fires it itself
        top = take['top']
        now = self.song().current_song_time
        early = self._beats(max(PREROLL_MIN_SECS, self._cfg['seam_ms'] / 1000.0 + 0.02))
        take['pre'] = None
        for name, size in FINE_GRID:
            line = math.floor((top - early) / size + 1e-9) * size
            if line - self._beats(LINE_MARGIN_SECS) > now:
                take['pre'] = (name, size, line)
                take['start_at'] = line
                return
        take['start_at'] = max(now, top - self._beats(PREROLL_SECS))

    def _fire_on(self, slot, name):
        # fire a slot on the next line of a launch quantization; it's off
        # again straight after (a take in hand keeps it off)
        song = self.song()
        song.clip_trigger_quantization = getattr(Live.Song.Quantization, name)
        try:
            slot.fire()
        finally:
            song.clip_trigger_quantization = Live.Song.Quantization.q_no_q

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
                self._fire_on(take['slot'], name)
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
        midi = bool(_attr(take['track'], 'has_midi_input', False))
        if midi:
            anchor = max(anchor, self._origin(take))    # Live started late: a loop from there
        unit = take['cycle'] if take['mode'] == 'top' and take['cycle'] else self._beats_per_bar()
        count = _whole(now - anchor, unit)
        take['anchor'] = anchor
        take['units'] = count
        take['loop_beats'] = count * unit
        end = anchor + count * unit
        # On a bar line (a loop from the top, with bar 1 moved), Live ends
        # the take itself on its launch quantization line, exactly there,
        # and blinks it until then. Else FirstLoop ends it. On a MIDI track
        # that's on the first 1/16 line past the end (plus a moment, so a
        # hit on the end that's a little late is in the take): Live then
        # ends it at a time known beforehand, and _aim has it play on in step.
        line = self._bar_line(end)
        take['end_at'] = end if line is None else line
        take['on_grid'] = line is not None and take['mode'] == 'top'
        tail = 0.0
        soonest = now + self._beats(AIM_MIN_SECS)
        if midi and song.is_playing and not (take['on_grid'] and take['end_at'] >= soonest):
            if not take['on_grid']:
                tail = self._beats(self._cfg['seam_ms'] / 1000.0)
            take['on_grid'] = False
            size = FINE_GRID[-1][1]
            take['line'] = math.ceil(max(take['end_at'] + tail, soonest) / size - 1e-6) * size
        take['stop_at'] = take.get('line', take['end_at'])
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
            elif take.get('pre') and song.is_playing:
                if not self._pre_start(take, now):
                    return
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
            self._catch_early(take, now)
        if 'end_at' not in take:
            return
        if 'closed_at' not in take:
            if song.is_playing:
                self._aim(take, now)
            if take.get('live_stops') and song.is_playing:
                if now >= take['stop_at']:
                    self._end_take(take, fire=False)    # Live ends it on the line
            elif now >= take['stop_at'] or not song.is_playing:
                self._end_take(take)
            else:
                self._blink_stop(take)
            return
        if 'finishing' in take:
            self._finish_later_loop(take)

    def _pre_start(self, take, now):
        # a MIDI take waiting for the line before the top; True once Live
        # has started it there (or FirstLoop had to)
        name, size, line = take['pre']
        slot = take['slot']
        if now < line:
            if 'pre_fired' in take:
                return False
            if now >= line - self._beats(LINE_MARGIN_SECS):
                self._pick_preroll(take)        # too late for this line: a nearer one
            elif now >= line - size + 1e-6:
                self._fire_on(slot, name)       # replaces the launch it blinks for
                take['pre_fired'] = take['blink_start'] = line
            else:
                self._blink_start(take)
            return False
        if slot.has_clip and slot.clip.is_recording:
            self._started(take, line)
        elif now < line + self._beats(LIVE_LAG_SECS):
            return False                        # Live starts it on its line: a moment more
        else:
            self.log_message('FirstLoop: Live did not start "%s" before the top; starting it now'
                             % take['track'].name)
            self._launch(take, armed_now=False)
        del take['start_at']
        return True

    def _origin(self, take):
        # the song beat a take's clip beat 0 was recorded at
        seen = sorted(take.get('origins') or [take['start_beat']])
        origin = seen[len(seen) // 2]
        near = round(origin / FINE_GRID[-1][1]) * FINE_GRID[-1][1]
        if 'pre_fired' in take and abs(origin - near) < IN_STEP_BEATS:
            return near                         # Live started it exactly on its line
        return origin

    def _catch_early(self, take, now):
        # Hits just before the top belong on it, and have to be there before
        # the take ends: Live plays the loop on at once, and takes up a
        # changed note only some 0.3 s later. Checked all through the take,
        # as Live shows a held note only once it is let go.
        if take['set_tempo'] or not take.get('midi') or take['top'] is None:
            return
        window = self._beats(self._cfg['seam_ms'] / 1000.0)
        if window <= 0 or now < take['top'] + window + self._beats(0.05) or 'origins' not in take:
            return
        take['early_wait'] = take.get('early_wait', 0) - 1
        if take['early_wait'] > 0:
            return
        take['early_wait'] = EARLY_TICKS
        slot = take['slot']
        start = take['top'] - self._origin(take)
        if start > 0 and slot.has_clip and slot.clip.is_recording:
            _early_to_start(slot.clip, start, window)

    def _aim(self, take, now):
        # As a take ends, Live plays it on from its loop's start (seen in Live
        # 12.4), so that is put, while it still records, where the loop will
        # be at that moment: no hits from before the top, and nothing to move
        # afterwards. Only just before the end: Live lengthens a note that is
        # held down meanwhile (seen in Live 12.4; _settle_midi cuts it).
        slot, end = take['slot'], take['stop_at']
        if not _attr(take['track'], 'has_midi_input', False):
            return
        if 'aimed' not in take and now >= end - self._beats(AIM_SECS):
            if not (slot.has_clip and slot.clip.is_recording):
                return
            origin = self._origin(take)
            start = max(0.0, take['anchor'] - origin)
            into = _round_loop(end - origin - start, take['loop_beats'])
            take['aimed'] = into
            slot.clip.loop_start = start + into
            slot.clip.start_marker = start + into
        size = FINE_GRID[-1][1]
        if 'line' in take and not take.get('live_stops') and now >= end - size + 1e-6:
            self._fire_on(slot, FINE_GRID[-1][0])
            take['live_stops'] = True

    def _note_origin(self, take, now):
        # Where the recording really starts, in song time: Live starts it a
        # little after the fire (0.01-0.3 beats in Live 12). The recording
        # clip's position says so; the median of the last few readings.
        slot = take['slot']
        if take['set_tempo'] or now - take.get('start_beat', now) < 0.25:
            return
        clip = _attr(slot, 'clip')      # None if its track was deleted in Live
        if clip is None or not _attr(clip, 'is_recording', False):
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
        # Live plays the clip on from its loop's start, in step with where it
        # was recorded (seen in Live 12.4). Its loop becomes the whole bars
        # or loops from the anchor; _align then moves it back into step if
        # needed (audio closed late).
        origin = self._origin(take)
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
        # The loop plays in step already (see _aim); the notes stay where they
        # are. The ends join up, and what was played before the loop's start
        # or after its end goes.
        if self._cfg['seam_ms'] > 0:
            joined = _join_seam(clip, start, length, self._beats(self._cfg['seam_ms'] / 1000.0))
            if joined:
                self.log_message('FirstLoop: joined %d note%s at the ends of "%s"'
                                 % (joined, 's' if joined != 1 else '', take['track'].name))
        notes = clip.get_notes_extended(0, 128, -10000.0, 100000.0)
        outside = [n.note_id for n in notes if not start - 1e-6 <= n.start_time < start + length - 1e-6]
        if outside:
            clip.remove_notes_by_id(outside)
            notes = clip.get_notes_extended(0, 128, -10000.0, 100000.0)
        # a note can't last past the end of the take (Live may have lengthened it)
        recorded = max(start + length, take['stop_at'] - origin)
        if any(n.start_time + n.duration > recorded + 1e-6 for n in notes):
            for n in notes:
                n.duration = min(n.duration, recorded - n.start_time)
            clip.apply_note_modifications(notes)
        # closed late, the start marker is not on the loop's start: _marker_tick
        # puts it there when that can't be heard
        late = take.get('aimed', 0.0) > 1e-6
        _place_loop(clip, start, length, None if late else start)
        if late:
            self._markers.append({'slot': take['slot'], 'clip': clip, 'start': start, 'wait': 2 * EARLY_TICKS})
        take['align'] = {'origin': origin, 'start': start, 'wait': JUMP_WAIT_TICKS, 'jumps': 0}

    def _marker_tick(self):
        # Moving the start marker of a clip that plays also moves what it
        # plays, for about half a second even if moved back at once (seen in
        # Live 12.4). So it waits until the clip has stopped, is launched
        # again, or has nothing to play for a moment.
        for m in list(self._markers):
            if self._refitting(m['clip']):
                continue
            clip = _attr(m['slot'], 'clip')
            if clip is None or clip != m['clip'] or _attr(clip, 'is_recording', False):
                self._markers.remove(m)
                continue
            start = m['start']
            off = clip.start_marker - start
            if _attr(m['slot'], 'is_triggered', False):
                if not (self._cfg['relaunch_in_step'] and any(e['slot'] == m['slot'] for e in self._phases)):
                    # else _phase_one sets it
                    clip.start_marker = start
                self._markers.remove(m)
            elif not clip.is_playing:
                clip.start_marker = start
                self._markers.remove(m)
            elif m['wait'] is not None:
                m['wait'] -= 1
                if m['wait'] <= 0:
                    m['wait'] = EARLY_TICKS // 4    # a quiet moment may be short
                    if _quiet(clip, abs(off) + self._beats(QUIET_SECS)):
                        clip.start_marker = start
                        clip.move_playing_pos(off)
                        self._markers.remove(m)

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

    # -------------------------------------------------------- tempo undo --
    # The first loop is taken as so many bars, and that sets the tempo. If
    # you played along with something that follows Live's tempo (a sequenced
    # sound, an arpeggiator), that then runs at another speed than you heard.
    # The tempo undo pad brings the old tempo back and makes the loop the
    # nearest whole number of bars at that tempo. Everything made since the
    # first loop is refitted with it, so it all still fits together; a second
    # press goes back again.

    def _note_fits(self, take, clip):
        # the first loop is fitted: what it is now, and at the tempo from before
        song = self.song()
        bpb = self._beats_per_bar()
        self._played_secs = take['loop_beats'] * 60.0 / song.tempo
        bars = max(1, int(round(self._played_secs * take['tempo'] / 60.0 / bpb)))
        self._fits = [{'tempo': song.tempo, 'bars': take['bars'], 'beats': take['loop_beats']},
                      {'tempo': take['tempo'], 'bars': bars, 'beats': bars * bpb}]
        self._older_clips = [s.clip for s in self._session_slots() if s.clip != clip]
        self._refitted = []

    def _session_slots(self):
        return [slot for track in self.song().tracks for slot in track.clip_slots if slot.has_clip]

    def _undo_fit(self):
        # what the tempo undo pad would change to, or None
        if not self._fits or not self._first_exists():
            return None
        now, other = self._fits
        if now['bars'] == other['bars'] and abs(now['tempo'] - other['tempo']) < SAME_TEMPO:
            return None
        return {'tempo': round(other['tempo'], 2), 'bars': other['bars']}

    def _on_tempo_undo(self):
        if self._busy() or self._undoing or self._refitted:
            return
        if not (self._fits and self._first_exists()):
            self._say('no first loop to undo the tempo of')
            return
        if self._undo_fit() is None:
            self._say('the first loop didn\'t change the tempo')
            return
        self._undoing = True
        self._undo_tick()

    def _undo_tick(self):
        # Changing a clip that plays is heard only some 0.3 s later, and a
        # new loop length moves where it plays (seen in Live 12.4). Launched
        # again on a line in the same tick, it starts there with all of it
        # in place, so the loops go on from beat to beat. The line has to be
        # a little ahead: just before one, wait until it has passed.
        if not self._undoing:
            return
        if self._take is not None or not self._first_exists():
            self._undoing = False
            return
        line = None
        if self.song().is_playing:
            line = self._undo_line()
            if line is None:
                return
        self._undoing = False
        self._undo_tempo(line)

    def _undo_line(self):
        # the nearest launch line far enough ahead: (quantization, beat)
        now = self.song().current_song_time
        soonest = now + UNDO_LEAD_SECS * max(f['tempo'] for f in self._fits) / 60.0
        lines = [((math.floor(now / size + 1e-9) + 1) * size, name) for name, size in FINE_GRID]
        lines = [x for x in lines if x[0] >= soonest]
        return min(lines)[::-1] if lines else None

    def _undo_tempo(self, line):
        song = self.song()
        old, new = self._fits
        k = new['beats'] / old['beats']
        now = song.current_song_time
        slots = [s for s in self._session_slots()
                 if not s.clip.is_recording and not any(_same(s.clip, c) for c in self._older_clips)]
        # where each loop is, in beats from its start, before anything changes
        into = [(s.clip, (s.clip.playing_position - s.clip.loop_start) % (s.clip.loop_end - s.clip.loop_start))
                for s in slots if line and s.clip.is_playing and s.clip.looping and s.clip.loop_end > s.clip.loop_start]
        due = dict((id(e), self._want(e, now) - e['loop_start']) for e in self._phases if 'ref' in e)
        shift = self._shift_to_bar(into, k, now)

        failed = 0
        quantization = song.clip_trigger_quantization
        try:
            if line:
                song.clip_trigger_quantization = getattr(Live.Song.Quantization, line[0])
            for slot in slots:
                try:
                    beats = next((b for c, b in into if c == slot.clip), None)
                    self._refit(slot, k, None if beats is None else beats * k + shift, now, line)
                except Exception:
                    failed += 1
                    self.log_message(traceback.format_exc())
        finally:
            song.clip_trigger_quantization = quantization
        self._set_tempo(new['tempo'])
        for e in self._phases:          # so a relaunch still starts in step
            if id(e) in due:
                clip = e['clip']
                e.update(loop_start=clip.loop_start, length=clip.loop_end - clip.loop_start, ref=now + self._shift)
                e['pos'] = e['loop_start'] + (due[id(e)] * k + shift) % e['length']

        self._fits = [new, old]
        self._first_info.update(bars=new['bars'], tempo=round(new['tempo'], 2))
        first = self._first[1]
        if self._cfg['name_in_live'] and (_name(first) or '').startswith('>> first loop'):
            self._mark_first(first, new['bars'])
        text = 'tempo %.2f BPM, the first loop is %d bar%s now%s' % (
            new['tempo'], new['bars'], 's' if new['bars'] != 1 else '', self._speed_text(new))
        if failed:
            text += '; %d clip%s could not be fitted (details in Log.txt)' % (failed, 's' if failed != 1 else '')
        self._say(text + ' - press again for %.2f' % old['tempo'])

    def _speed_text(self, fit):
        # whole bars at the old tempo are seldom exactly as long as you played
        off = (self._played_secs / (fit['beats'] * 60.0 / fit['tempo']) - 1.0) * 100.0
        if abs(off) < 0.05:
            return ''
        return ', %.1f%% %s than you played it' % (abs(off), 'faster' if off > 0 else 'slower')

    def _shift_to_bar(self, into, k, now):
        # how far (up to half a bar) the refitted loops move so the first
        # loop's start is on a bar line again; the longest loop playing says
        # where, if the first one isn't
        if not into or not self._cfg['align_grid']:
            return 0.0
        first = self._first[1]
        beats = ([b for c, b in into if c == first]
                 or [max(into, key=lambda x: x[0].loop_end - x[0].loop_start)[1]])[0]
        bpb = self._beats_per_bar()
        return (now - beats * k + bpb / 2.0) % bpb - bpb / 2.0

    def _refit(self, slot, k, into, now, line):
        # Everything in a clip to k times its beat, for a tempo k times as
        # fast. One that plays (into: how far into its refitted loop it is
        # now) is launched on the line, from where it is by then.
        clip = slot.clip
        waiting = [m for m in self._markers if m['clip'] == clip]
        start = (waiting[0]['start'] if waiting else clip.start_marker) * k
        play_at = start
        if into is not None:
            length = (clip.loop_end - clip.loop_start) * k
            play_at = clip.loop_start * k + (into + line[1] - now) % length
            if clip.end_marker < clip.loop_end * k:
                clip.end_marker = clip.loop_end * k
            clip.start_marker = play_at
            slot.fire()
            self._refitted.append({'clip': clip, 'into': into, 'beat': now, 'length': length, 'jumps': 0,
                                   'check': line[1] + self._beats(UNDO_CHECK_SECS),
                                   'until': line[1] + self._beats(5 * UNDO_CHECK_SECS)})
        self._markers = [m for m in self._markers if m['clip'] != clip]
        if abs(play_at - start) > 1e-6:
            # it goes back once the clip stops: this far, doing it in a quiet
            # moment put the loop beats out of step (seen in Live 12.4)
            self._markers.append({'slot': slot, 'clip': clip, 'start': start, 'wait': None})
        if clip.is_midi_clip:
            notes = clip.get_notes_extended(0, 128, -10000.0, 100000.0)
            if k > 1:
                _scale_loop(clip, k, play_at)
            for n in notes:
                n.start_time = round(n.start_time * k, 9)
                n.duration = n.duration * k
            clip.apply_note_modifications(notes)
            if k <= 1:
                _scale_loop(clip, k, play_at)
        elif clip.warping:              # an unwarped clip plays at its own speed anyway
            before = _markers(clip)
            real = before[:-1]          # the last is Live's shadow marker (see _scale_audio)
            (b0, s0), (b1, s1) = real[0], (real if len(real) > 1 else before)[-1]
            for beat, _ in (reversed(real) if k > 1 else real):
                if abs(beat) > 1e-6:
                    clip.move_warp_marker(beat, beat * (k - 1.0))
            if len(real) < 2:           # nothing but the start: pin the end too
                self._pin_marker(clip, (b0 * k, s0), (s1 - s0) / (b1 - b0) / k, clip.loop_end * k)
            _scale_loop(clip, k, play_at)

    def _refitting(self, clip):
        return any(_same(r['clip'], clip) for r in self._refitted)

    def _refitted_tick(self):
        # Did Live start them all on the line? One that plays elsewhere is moved
        if not self._refitted:
            return
        song = self.song()
        now = song.current_song_time
        left = []
        for r in self._refitted:
            clip = r['clip']
            if not song.is_playing or now > r['until']:
                continue
            if now >= r['check'] and _attr(clip, 'is_playing', False):
                length = r['length']
                want = clip.loop_start + (r['into'] + now - r['beat']) % length
                off = (want - clip.playing_position + length / 2.0) % length - length / 2.0
                if abs(off) <= IN_STEP_BEATS or r['jumps'] >= 3:
                    continue
                clip.move_playing_pos(off)
                r['jumps'] += 1
                r['check'] = now + self._beats(UNDO_CHECK_SECS)
                self.log_message('FirstLoop: moved a refitted loop %.3f beats into step' % off)
            left.append(r)
        self._refitted = left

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
            self._note_fits(take, clip)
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


def _early_to_start(clip, start, window):
    """A hit up to `window` beats before a loop's start, with none of its
    pitch just after it, is the hit on the start, a little early: it moves
    there. The rest is left for _join_seam. Returns how many moved."""
    notes = clip.get_notes_extended(0, 128, start - window, 2 * window)
    late = set(n.pitch for n in notes if n.start_time >= start - 1e-6)
    nearest = {}
    for n in notes:
        if n.pitch not in late and n.start_time >= start - window:
            if n.pitch not in nearest or n.start_time > nearest[n.pitch].start_time:
                nearest[n.pitch] = n
    ids = set(n.note_id for n in nearest.values())
    if ids:
        for n in notes:
            if n.note_id in ids:
                n.start_time = start
        clip.apply_note_modifications(notes)
    return len(ids)


def _join_seam(clip, start, length, window):
    """Make a MIDI loop's ends meet, moving as little as possible. Per pitch:
    the hit on the start is the one just after it, else the nearest just
    before it (moved onto it), else one just past the end (as late as it
    was). The same hit played again at the end, up to half a window before
    it or past it, goes, and the one on the start is as loud as the louder.
    Every other hit stays: a flam or a pickup before the end, and one before
    the start goes to the end of the loop unless something is there. Returns
    how many notes were changed or removed."""
    if window <= 0 or length <= 4 * window:
        return 0
    end = start + length
    by_pitch = {}
    for n in clip.get_notes_extended(0, 128, -10000.0, 100000.0):
        t = n.start_time
        kind = ('early' if start - window <= t < start - 1e-6 else
                'first' if start - 1e-6 <= t < start + window else
                'last' if end - window <= t < end - 1e-6 else
                'past' if end - 1e-6 <= t < end + window else None)
        if kind:
            by_pitch.setdefault(n.pitch, {}).setdefault(kind, []).append(n)
    changes, drop = {}, []              # note_id: (start, velocity)
    for kinds in by_pitch.values():
        for group in kinds.values():
            group.sort(key=lambda n: n.start_time)
        early, first, last, past = [kinds.get(k, []) for k in ('early', 'first', 'last', 'past')]
        if start < 1e-6 and first and first[0].start_time < 1e-6 and last:
            # it sounded already as the recording began, so Live put it there:
            # the one before the end is where it was really hit
            drop.append(first.pop(0).note_id)
            if not first and not past:
                continue
        same = list(past)               # hits on the end: the start's, a loop later
        if first:
            hit, at = first[0], first[0].start_time
        elif early:
            hit, at = early.pop(), start
        elif past:
            hit = same.pop(0)
            at = max(start, hit.start_time - length)
        else:
            continue                    # only a pickup before the end: it stays
        if not past and last and last[-1].start_time >= end - window / 2.0:
            same.append(last[-1])
        velocity = max([getattr(n, 'velocity', 0) for n in [hit] + same])
        if abs(hit.start_time - at) > 1e-9 or velocity != getattr(hit, 'velocity', 0):
            changes[hit.note_id] = (at, velocity)
        drop += [n.note_id for n in same]
        for n in early:
            if last or past:
                drop.append(n.note_id)
            else:
                changes[n.note_id] = (n.start_time + length, getattr(n, 'velocity', 0))
    if drop:            # first, so a moved note never lands on one still there
        clip.remove_notes_by_id(drop)
    if changes:
        notes = clip.get_notes_extended(0, 128, -10000.0, 100000.0)
        for n in notes:
            if n.note_id in changes:
                n.start_time, n.velocity = changes[n.note_id]
                n.duration = min(n.duration, length)
        clip.apply_note_modifications(notes)
    return len(changes) + len(drop)


def _quiet(clip, beats):
    # nothing sounds or starts in a playing MIDI clip for this many beats
    if not clip.is_midi_clip:
        return False
    start, length = clip.loop_start, clip.loop_end - clip.loop_start
    if beats >= length:
        return False
    at = clip.playing_position - start
    for n in clip.get_notes_extended(0, 128, start, length):
        t = n.start_time - start
        if (t - at) % length < beats or (at - t) % length < min(n.duration, length - t) + 0.05:
            return False
    return True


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
    if play_at is not None:
        clip.start_marker = play_at
    clip.looping = True


def _scale_loop(clip, k, start_marker):
    # a clip's loop to k times its beat, in an order Live accepts: the ends
    # move first if it grows, last if it shrinks
    loop_start, loop_end = clip.loop_start * k, clip.loop_end * k
    end = loop_end if clip.end_marker == loop_end else clip.end_marker * k     # _refit may have moved it already
    values = [('end_marker', end), ('loop_end', loop_end), ('loop_start', loop_start), ('start_marker', start_marker)]
    for name, beat in (values if k > 1 else values[::-1]):
        if abs(getattr(clip, name) - beat) > 1e-9:
            setattr(clip, name, round(beat, 9))


def _same(a, b):
    try:
        return a == b
    except Exception:       # one was deleted in Live meanwhile
        return False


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
