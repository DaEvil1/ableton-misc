FirstLoop - turns the MPD218 into a looping controller for Live 12
(written 6 Dec 2026)

The pads (the default layout; the panel shows and changes it)
  Pad Bank A: looping
   13  14  15  16       16  loop: press to record, press again to close
    9  10  11  12       15  redo: delete the last loop and record it again
    5   6   7   8       13  save what's playing now as a section
    1   2   3   4       1-8 launch section 1-8
  Pad Bank B: helpers
   13  14  15  16       13/14  select the track to the left / right
    9  10  11  12       15  mute / unmute the selected track
                        16  undo (Live's undo)
                        12  tempo back to what the first loop set
                        11  metronome on/off
                         9  stop all clips
  Pad Bank C: free. FirstLoop leaves these pads alone, so they reach Live
  as notes and play the selected track when it's armed (a drum rack or an
  instrument).
  Pads with no job do nothing. Only the MPD218 is listened to; the
  Maschine, S61 and MicroLab are not affected.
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
  nothing jumps when you first touch one. Live's status bar and the panel
  show the new value.
  The knobs send CC 3, 9, 12-15 (bank A), 16-21 (B) and 22-27 (C) on channel
  1 in the MPD218 factory preset; if yours differ, set knob_ccs and
  knob_channel in settings.json. If the preset sends steps (relative)
  instead of a position (absolute, 0-127), set "Knobs send" to Steps.

Loops (pad 16)
  The first loop sets the tempo. Press: recording starts on the selected
  track (armed for you) at that moment. Press again: the tempo is set so the
  loop is exactly 4 bars, the clip is fitted and keeps looping, and the bar
  grid is moved so bar 1 is where you closed it. If 4 bars gives a tempo
  outside 80-160 BPM, it counts 2 or 8 bars instead.
  Later loops record on whichever track is selected in Live, starting and
  ending on the bar like normal Live recording. The tempo stays put.
  As long as the loop that set the tempo exists, the tempo stays put. Delete
  it (with redo, or by hand on any track) and the next loop, on any track,
  sets the tempo again.
  Messed up while recording? Redo starts over. Deleting the clip (or its
  track) in Live works too: the recording is forgotten, and the next press
  of the loop pad records afresh.
  Layers: if the selected track is already playing a loop, pad 16 copies the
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
     "FirstLoop: ready (A16 loop, A15 redo, A13 save section, A1-8 sections,
     B9, B11-16 helpers)".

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
  bars 4, tempo range 80-160, move bar 1 on, cancel under 1 s, new track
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
