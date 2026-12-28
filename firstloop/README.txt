FirstLoop - turns the MPD218 into a looping controller for Live 12
(written 6 Dec 2026)

The pads (the default layout; the panel shows and changes it)
  Pad Bank A: looping
   13  14  15  16       16  loop: press to record, press again to close;
                            later loops start on the top of the first loop
    9  10  11  12       14  loop now: the same, but later loops start at once
                        15  redo: delete the last loop and record it again
    5   6   7   8       13  save what's playing now as a section
    1   2   3   4       1-8 launch section 1-8
  Pad Bank B: helpers
   13  14  15  16       13/14  select the track to the left / right
    9  10  11  12       15  mute / unmute the selected track
                        16  undo (Live's undo)
                        12  tempo back to what the first loop set
                        11  metronome on/off
                        10  undo the first loop's tempo change (again: redo it)
                         9  stop all clips
  Pad Bank C: free. FirstLoop leaves these pads alone, so they reach Live
  as notes and play the selected track when it's armed (a drum rack or an
  instrument).
  Pads with no job do nothing. Only the MPD218 (and the Stream Deck Pedal,
  below) is listened to; the Maschine, S61 and MicroLab are not affected.
  The Pad Bank and Control Bank buttons switch the MPD218 itself: it sends
  other notes (and CCs) for the same pads (and knobs). It doesn't tell Live
  when you switch, so the panel finds out from the next pad you press or
  knob you turn. FirstLoop can't switch the bank for you.

The knobs (K1-K6, Control Bank A; B and C are free for your own uses)
  K1 tempo, 0.5 BPM a step. While the first loop is recording it does
     nothing (that loop sets the tempo); bank B pad 12 brings back the first
     loop's tempo. Recorded audio follows the tempo; more than about 10%
     away from where it was recorded starts to sound stretched.
  K2 volume, K3 send A, K4 send B: of the selected track (the layer you
     just recorded is selected, so that's usually the mic or instrument
     you're playing). Sends A and B go to Live's first two return tracks.
  K5 pitch of the loop playing on the selected track (else the last loop
     recorded): 3 steps a semitone. Audio clips use the clip's transpose;
     MIDI clips get their notes moved.
  K6 the first macro of the first rack on the selected track. Put an Audio
     Effect Rack on the mic and map its Macro 1 to whatever you want on a
     knob (filter, reverb size, dry/wet...).
  Knobs change things from where they are, not to where the knob points, so
  nothing jumps when you first touch one. A knob sending a position has only
  128 of them, so the tempo knob reaches about 63 BPM between its two ends,
  around wherever the tempo was. The MPD218's knobs turn endlessly: set them
  to relative (INC/DEC) in Akai's MPD218 Editor and "Knobs send" to Steps,
  and there is no end. Live's status bar and the panel
  show the new value.
  The knobs send CC 3, 9, 12-15 (bank A), 16-21 (B) and 22-27 (C) on channel
  1 in the MPD218 factory preset; if yours differ, set knob_ccs and
  knob_channel in settings.json. If the preset sends steps (relative)
  instead of a position (absolute, 0-127), set "Knobs send" to Steps.

The Stream Deck Pedal (the middle and left pedals record loops)
  The Elgato Stream Deck Pedal's middle pedal does what pad A16 does (loop,
  from the top) and the left one what A14 does (loop now): press to record,
  press again to close, and the rest of "Loops" below. The right pedal does
  nothing until you give it a job in the panel (any pad job but a section).
  Changes apply without restarting Live.
  FirstLoop reads the pedal itself, so it needs nothing else and no
  Control Surface row. Plug it in or out at any time; FirstLoop looks for
  it every 2 s. It's checked every 10 ms, so a press lands within about
  10 ms of a pad press.
  The Stream Deck app still sees the pedal too and does whatever it has set
  for each pedal (typing a key, say). In the Stream Deck app, give the
  pedals FirstLoop uses no action, or they do both.

Loops (pads 16 and 14)
  The first loop sets the tempo. Press: recording starts on the selected
  track (armed for you) at that moment. Press again: the tempo is set so the
  loop is exactly 4 bars, the clip is fitted and keeps looping, and the bar
  grid is moved so bar 1 is where you closed it. If 4 bars gives a tempo
  outside 80-160 BPM, it counts 2 or 8 bars instead.
  Tempo undo (bank B pad 10): if you play along with something that follows
  Live's tempo (a sequenced sound, an arpeggiator, a synced delay), a first
  loop counted as the wrong number of bars makes that run slower or faster
  than you heard it. Pad 10 brings back the tempo from before the loop and
  makes the loop the nearest whole number of bars at that tempo (the panel
  shows both before you press). Played at 125 BPM for 11.6 s, say: 4 bars
  at 82.5 BPM become 6 bars at 125. Press again to go back.
  - The loop then plays a little faster or slower than you played it, as it
    has to be whole bars; Live's status bar says how much. Usually 1-2%; at
    worst (5.5 bars, say) about 10%, more for a loop of 1-3 bars.
  - Everything made since the first loop is refitted too: layers, sections
    and other session clips, MIDI and warped audio. Clips from before it
    stay as they are, as does what's already in the arrangement, and
    controller moves (pitch bend, mod wheel) recorded in a clip.
  - A layer recorded with a tempo-synced sound after the first loop changes
    speed, so press it before you add those.
  - The loops play on from where they are, with one skip of up to half a
    bar, so the first loop's start is on a bar line (unless "Move bar 1" is
    off). Live launches them again on the next 1/16 to 1/4 line at least
    0.12 s ahead, so it happens a moment after the press (checked in Live
    by recording what comes out: no gap and no wrong notes). The clips'
    start markers stay where they were launched until the clips stop.
  - FirstLoop knows the old tempo until Live restarts.
  Later loops record on whichever track is selected in Live. The tempo stays
  put. They record until you press again; there are two ways to start one:
  - Loop (pad 16, middle pedal): recording starts on the next top of the
    first loop (the panel shows "waits for the top"), and the loop is a
    whole number of first loops long. Pressed just after a top, it waits
    for the next one (starting at once missed what you'd played since the
    top, and made the loop jump as it closed). Pressing again while it
    waits cancels it, and the track stays armed: tap Loop twice to try
    things out on a new layer track before recording it. The slot blinks in Live while it waits, from the last of
    Live's launch quantization lines (every 1, 2, 4 or 8 bars from the
    song's start) before the top: often the whole wait, at least its last
    bar. On an audio track Live itself starts the take on that line,
    exactly on the top. On a MIDI track Live starts recording on the beat
    before the top (a half or a quarter beat if you press later than that),
    so a hit on the top (or a little early) is in the take; the loop still
    starts on the top, on the clip's own grid. Either way it plays in step
    the moment it closes, from its first hit (checked in Live).
  - Loop now (pad 14, left pedal): recording starts at the press, and the
    loop is a whole number of bars long, counted from the press.
    Live starts recording about 35 ms after the press; on a playing track
    (a layer, see below) about 1/8 s, as the copied track gets ready. Loop
    copies the track while it waits, so it starts on the top.
  Either pad closes either kind. Closing records on to the end of the loop
  (or bar) you're in; within a beat after one ended, it ends on that one
  instead and the bit after it is dropped. Either way the loop then plays
  in step with what it was recorded over: FirstLoop reads where Live really
  started recording and, if the loop is shorter than the recording, moves
  it into step (checked in Live to within 1 ms).
  Stop a loop and launch it again (a click in Live, or a section) and it
  picks up where it would be had it never stopped, so you can strip the
  loops back and build them up again: Live starts a clip from its start
  marker on the launch quantization line, and FirstLoop moves that marker
  while the clip blinks. A loop two or four loops long launched on a bar in
  its second half plays its second half (checked in Live). Launched
  unquantized, it is moved into step as it starts. After the transport
  stops, the first loop you launch starts from its start and the others
  follow it. FirstLoop knows this only for loops it recorded since Live
  started; turn it off with "Relaunched loops play in step" in the panel.
  While it closes, the clip blinks in Live. A Loop (from the top) is ended
  by Live itself, exactly on the end of the loop. A Loop now, or a MIDI loop
  you close late, ends off Live's bar lines: on a MIDI track Live ends it on
  the next 1/16 line (a Loop now at least 80 ms past the end, so a hit on
  the end that's a little late is in the take). It then plays on in step,
  but what the loop has before that line is first heard the next time
  round, so close before the end of the loop rather than after it.
  The clip's start marker may stay a little after the loop's start then,
  until the clip stops or has nothing to play for a moment.
  The ends of a later MIDI loop join up: a hit at its start and the same
  drum (or note) at its end are one hit, a loop apart. A hit up to 80 ms
  before the start moves onto it; other hits stay where you played them. If
  the same drum is hit again at the end (up to 40 ms before it, or just
  past it), that one goes, and the one on the start is as loud as the
  louder. Flams and pickups stay. The panel's "Join MIDI notes at a loop's
  ends" sets the 80 ms (the 40 is half of it); 0 turns it off. Keep it
  under a 16th note (about 110 ms at 135 BPM), or a 16th just before the
  start would be pulled onto it.
  Live's launch quantization is off while FirstLoop starts and ends a take
  (FirstLoop times them itself, or sets a line for a moment to make Live
  blink) and back as it was afterwards; MIDI record quantization is left as
  you set it (except for the first loop).
  As long as the loop that set the tempo exists, the tempo stays put. Delete
  it (with redo, or by hand on any track) and the next loop, on any track,
  sets the tempo again.
  Messed up while recording? Redo starts over. Deleting the clip (or its
  track) in Live works too: the recording is forgotten, and the next press
  of the loop pad records afresh.
  Layers: if the selected track is already playing a loop, a loop pad copies the
  track, empties the copy (also in the arrangement), disarms the original
  and records the new layer on the copy. So "This is the way" layers each
  get their own track without you copying anything. With a Komplete Kontrol
  instrument the copy takes about a second to load.
  A second press within 1 second cancels the take.
  Audio tracks work too (mic, FP-90X), but are less tested.

Arrangement Record (to keep what you hear)
  Turn on Arrangement Record before you start and leave it on: the
  arrangement keeps what you play and what the loops play, as it sounds.
  - Every take is kept there: the ones you threw away with redo, the ones
    you deleted in the session, and what you played on an armed track
    between loops. Deleting a session clip never takes it out of the
    arrangement; what it played up to then stays.
  - The tempo the first loop sets is in the arrangement's tempo lane.
  - Layers are kept on their own tracks, from when they start recording.
  - Live writes it all into the arrangement when Arrangement Record stops,
    so you see the clips only then.
  - To record at once on a track that isn't armed, FirstLoop switches
    Arrangement Record off and on. Live then plays the arrangement's tempo
    lane, which can have an older tempo (the set's tempo from before the
    first loop), so FirstLoop puts the tempo back straight after (within
    about 10 ms). When you stop Arrangement Record yourself, Live can jump
    to that older tempo too: bank B pad 12 brings back the first loop's.
  - Moving bar 1 when the first loop closes skips the song ahead by up to a
    bar, so the arrangement has that much silence there (once per first
    loop). Select it and use Delete Time (Ctrl+Shift+Delete) to close it,
    or turn off "Move bar 1" (then layers and sections can be out of step
    with the first loop).
  - A layer's track is a copy, and Live copies the original's take lanes
    with it; FirstLoop can't empty those. They don't play, and you only see
    them if you show that track's take lanes.
  - Tested with audio tracks; MIDI tracks should behave the same but
    haven't been tried.

Redo (pad 15)
  Listen to a loop as long as you like; if it isn't right, press 15. The
  loop is deleted and recording starts again right away on the same track
  (no new track). Close it with 16. Redoing the first loop sets the tempo
  again. Pressing 15 while still recording throws that take away and starts
  over. Redo only touches the last loop FirstLoop made. For one wrong hit in
  a MIDI loop, deleting the note in the clip is often quicker.

Sections (pads 13 and 1-8)
  Pad 13 saves the clips playing right now as a new scene named "Section N"
  (Live's Capture and Insert Scene) and puts it on the next free pad 1-8.
  Pads 1-8 launch their section, with the normal launch quantization.
  Tracks that weren't playing are stopped by it. Deleting a section's scene
  frees its pad; the other pads keep theirs.

Install (once)
  0. Live loads it from User Library\Remote Scripts\FirstLoop, which is a
     link (directory junction) to this folder in the repo; see the repo's
     README.md for the command.
  1. Preferences > Link, Tempo & MIDI: a Control Surface row with
     Control Surface = FirstLoop, Input = MPD218, Output = None, and no
     other row using the MPD218.
  2. Restart Live after any change to the script. The status bar shows
     "FirstLoop: ready (A16 loop, A14 loop now, A15 redo, A13 save section,
     A1-8 sections, B9-16 helpers, left pedal loop now, middle pedal
     loop)".

Test it outside a jam first
  - First loop on a drum track, then a loop on another track, then a second
    layer on a mic track (should make a copy of the track).
  - With Arrangement Record on: does the tempo lane show the jump, and does
    the loop hiccup when the bar grid moves? If it does, turn off
    "Move bar 1 to where the loop closes" in the panel.
  - Open the panel and check it follows along.
  - With Arrangement Record on, play a few loops, then turn it off and look
    at the arrangement (python tools/arrangement_test.py does this too).
  - Save two sections and switch between them.
  If something goes wrong, the status bar says so and the details are in
  Log.txt; just ask Claude to look. Tests: python tests/test_firstloop.py
  and python tests/test_panel.py from the repo root.

The panel (settings and what FirstLoop is doing)
  pythonw firstloop\panel.py     (from the repo; python instead shows a console)
  or the FirstLoop shortcut opens http://localhost:8218 in a window of its
  own (Chrome or Edge without tabs; --tab for a normal tab): the pad map
  with what each pad does right now (recording, which sections are
  saved), the knobs and what they would change right now, the tempo and
  which loop set it, and the settings. The A/B/C tabs switch banks; click a
  pad or knob to give it another job.
  Save writes settings.json next to this file (not in git; only what
  differs from the defaults). Live picks most changes up within a second,
  knobs included; the pad layout and the MIDI settings need a Live
  restart, and the panel says so. Close the tab and the panel stops a minute later.
  It needs nothing but Python 3, and Live doesn't need it to run.
  A pad flashes, with its bank letter, when Live gets a press from it, so
  you can see whether a pad reaches Live at all. Pads with no job aren't
  listened to, so they never flash. Knobs flash the same way, all of them.
  With Live: FirstLoop opens the panel about 3 s after Live starts, and the
  panel (and its window) closes when Live closes. Turn this off with "Open
  this panel when Live starts". You can still open it any time with the
  shortcut and close it by closing its window; opened that way without
  Live, it stops a minute after its window closes. The panel itself is
  small: about 14 MB of memory and next to no CPU.
  The panel is started with pythonw.exe (or python.exe) found on PATH,
  since Live's own Python has none; if that fails, Live's status bar says
  so and Log.txt has the details.
  Shortcuts: python firstloop\panel.py --shortcuts on (or off) puts
  FirstLoop, with its icon, on the Desktop and in the Start menu (All
  apps). Windows doesn't let programs pin to the taskbar: right-click
  either one > Pin to taskbar. The icon is firstloop.ico, drawn by
  make_icon.py (run it again after changing the design).

Settings (defaults in settings.py; your changes in settings.json)
  bars 4, tempo range 80-160, the middle pedal loops (from the top) and the
  left one loops now, move bar 1 on, cancel under 1 s, new track
  for layers on, mark things in Live on, pads on channel 10 as notes, knobs
  on channel 1 sending a position, and the pad and knob layout above. Pads
  are named by bank and number (A16, B3); a settings file from before the
  banks has only numbers, which count as bank A. A bad value in
  settings.json is reported in Live's status bar and the panel, and its
  default is used.

Marked in Live (setting "mark things in Live")
  The clip that set the tempo is named ">> first loop (4 bars)" and
  coloured yellow; layer tracks are numbered: Mic - Clean, Mic - Clean 2, 3.

While the first loop is recording, launch quantization and record
quantization are switched off and put back afterwards.

History
  6 Dec 2026: first version; fixed after the first real test (the loop never
  finished, so every press re-closed the first take); only the first loop
  sets the tempo; layers get their own track; section pads.
  Settings file, live reload, status for the panel, browser panel,
  first loop and layer tracks marked in Live.
  7 Dec 2026: the panel opens with Live and closes with it. Pad banks:
  helpers on bank B, bank C free for playing. Knobs: tempo, volume, sends,
  pitch, macro. Audio first loops loop, at their own speed, in Live 12:
  its warp markers end with a "shadow" marker that can't be moved, which
  made the loop play once, so a warp marker is added at the loop's end
  instead. Deleting the clip being recorded no longer makes the next press
  record a new clip that ends up half a second long (999 BPM); a clip that
  doesn't match the presses keeps the press tempo. Closing a loop before
  Live has started recording it (it waits for the launch quantization line)
  cancels it, instead of Live recording on until stopped by hand. The first loop's name
  is plain text so the Maschine script doesn't fail on it.
  8 Dec 2026: Arrangement Record keeps it all. With it on, the first press
  on a track that wasn't armed did nothing (Live doesn't record at once on
  a track armed in the same moment), so the second press started the take;
  Arrangement Record is now off while arming and launching. Moving bar 1
  stopped the arrangement keeping anything after it; Arrangement Record is
  switched off and on after the jump, and the tempo is set after it. A take
  thrown away with redo is deleted while it records, so the arrangement
  keeps it.
  10 Dec 2026: the Stream Deck Pedal. Its middle pedal records loops; the
  other two can be given any pad job in the panel. Live's Python has no
  ctypes, so the pedal is read with _winapi, checked every 10 ms by Live's
  own timer.
  Later loops record until you close them, with two ways to start: on the
  first loop's next top (Loop: pad 16, middle pedal) or at the press (Loop
  now: pad 14, left pedal). They used to start and end on Live's launch
  quantization line: at 4 bars a take started up to 4 bars after the press,
  and a press before that cancelled it, so it seemed to stop at random.
  Now FirstLoop times both ends itself (every 10 ms), and puts the loop in
  step with what it was recorded over.
