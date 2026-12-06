FirstLoop - turns the MPD218 into a looping controller for Live 12
(written 6 Dec 2026)

The pads (the same on banks A, B and C)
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
    the loop hiccup when the bar grid moves? If it does, set
    ALIGN_GRID = False.
  - Save two sections and switch between them.
  If something goes wrong, the status bar says so and the details are in
  Log.txt; just ask Claude to look. Tests: python tests/test_firstloop.py
  from the repo root.

Settings (top of FirstLoop.py; restart Live after changing)
  BARS = 4, BPM_RANGE = (80, 160), ALIGN_GRID = True,
  CANCEL_UNDER_SECONDS = 1.0, NEW_TRACK_FOR_LAYERS = True, and the pad layout.

While the first loop is recording, launch quantization and record
quantization are switched off and put back afterwards.

History
  6 Dec 2026: first version; fixed after the first real test (the loop never
  finished, so every press re-closed the first take); only the first loop
  sets the tempo; layers get their own track; section pads.
