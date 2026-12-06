FirstLoop - turns the MPD218 into a looping controller for Live 12
(written 6 Dec 2026)

The pads (the same on banks A, B and C; the default layout, see the panel)
   13  14  15  16       16  loop: press to record, press again to close
    9  10  11  12       15  redo: delete the last loop and record it again
    5   6   7   8       13  save what's playing now as a section
    1   2   3   4       1-8 launch section 1-8
  Pads 9-12 and 14 do nothing. Only the MPD218 is listened to; the
  Maschine, S61 and MicroLab are not affected.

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
  Layers: if the selected track is already playing a loop, pad 16 copies the
  track, empties the copy (also in the arrangement), disarms the original
  and records the new layer on the copy. So "This is the way" layers each
  get their own track without you copying anything. With a Komplete Kontrol
  instrument the copy takes about a second to load.
  A second press within 1 second cancels the take.
  Arrangement recording can run the whole time, so playing before the first
  loop is kept. Audio tracks work too (mic, FP-90X), but are less tested.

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
     "FirstLoop: ready (16 loop, 15 redo, 13 save section, 1-8 sections)".

Test it outside a jam first
  - First loop on a drum track, then a loop on another track, then a second
    layer on a mic track (should make a copy of the track).
  - With Arrangement Record on: does the tempo lane show the jump, and does
    the loop hiccup when the bar grid moves? If it does, turn off
    "Move bar 1 to where the loop closes" in the panel.
  - Open the panel and check it follows along.
  - Save two sections and switch between them.
  If something goes wrong, the status bar says so and the details are in
  Log.txt; just ask Claude to look. Tests: python tests/test_firstloop.py
  and python tests/test_panel.py from the repo root.

The panel (settings and what FirstLoop is doing)
  pythonw firstloop\panel.py     (from the repo; python instead shows a console)
  or the FirstLoop shortcut opens http://localhost:8218 in a window of its
  own (Chrome or Edge without tabs; --tab for a normal tab): the pad map
  with what each pad does right now (recording, which sections are
  saved), the tempo and which loop set it, and the settings. Click a pad
  to give it another job.
  Save writes settings.json next to this file (not in git; only what
  differs from the defaults). Live picks most changes up within a second;
  the pad layout, MIDI channel and trigger type need a Live restart, and
  the panel says so. Close the tab and the panel stops a minute later.
  It needs nothing but Python 3, and Live doesn't need it to run.
  A pad flashes, with its bank letter, when Live gets a press from it, so
  you can see whether a pad reaches Live at all. Pads with no job aren't
  listened to, so they never flash.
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
  for layers on, mark things in Live on, channel 10, notes, and the pad
  layout above. A bad value in settings.json is reported in Live's status
  bar and the panel, and its default is used.

Marked in Live (setting "mark things in Live")
  The clip that set the tempo is named "★ first loop (4 bars)" and
  coloured yellow; layer tracks are numbered: Mic - Clean, Mic - Clean 2, 3.

While the first loop is recording, launch quantization and record
quantization are switched off and put back afterwards.

History
  6 Dec 2026: first version; fixed after the first real test (the loop never
  finished, so every press re-closed the first take); only the first loop
  sets the tempo; layers get their own track; section pads.
  Settings file, live reload, status for the panel, browser panel,
  first loop and layer tracks marked in Live.
