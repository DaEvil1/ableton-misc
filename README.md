# ableton-misc

Tooling around live looping and improvising in Ableton Live 12.

| Folder | What | Runs in |
| --- | --- | --- |
| [firstloop/](firstloop/) | MPD218 looping controller (and the Stream Deck Pedal for loops): first loop sets the tempo, redo, layers on new tracks, section pads, helper pads on bank B, knobs for tempo, volume, sends, pitch and a macro | Live itself (a Remote Script) |
| [firstloop/panel.py](firstloop/panel.py) | Panel for FirstLoop: live pad map and settings. Opens with Live and closes with it, or use the FirstLoop shortcut | any Python 3: `pythonw firstloop\panel.py` |
| [analysis/](analysis/) | MIDI export, audio transcription and offline mixdowns of finished sets | a Python 3 venv, see `analysis/requirements.txt` |
| [tools/live_test.py](tools/live_test.py), [tools/arrangement_test.py](tools/arrangement_test.py), [tools/liveprobe/](tools/liveprobe/) | Try FirstLoop in a running Live: LiveProbe (a control surface) presses its pads, turns its knobs, deletes clips and reports what Live has, the arrangement included; live_test.py runs the cases and checks the results, arrangement_test.py does the same with Arrangement Record on. Use a test set | LiveProbe in Live; `python tools/live_test.py --test-set` |
| [tests/](tests/) | Tests for firstloop against a small simulated Live, and for the panel | any Python 3: `python tests/test_firstloop.py`, `python tests/test_panel.py` |

## Installing firstloop

Live loads Remote Scripts from `Documents\Ableton\User Library\Remote Scripts`.
Link that folder to this repo once, so Live always runs the version here
(a directory junction needs no admin rights). In PowerShell:

    New-Item -ItemType Junction -Path "$env:USERPROFILE\Documents\Ableton\User Library\Remote Scripts\FirstLoop" -Target "C:\repos\ableton-misc\firstloop"

Then in Live: Preferences > Link, Tempo & MIDI, a Control Surface row with
FirstLoop, Input MPD218, Output None. Restart Live after every change to the
script. Details and the pad map are in [firstloop/README.txt](firstloop/README.txt).

When something goes wrong in Live, the script's messages and errors are in
`%APPDATA%\Ableton\Live 12.x.x\Preferences\Log.txt`.

## Trying FirstLoop in Live

Link `tools/liveprobe` like FirstLoop (as `Remote Scripts\LiveProbe`) and
add LiveProbe in a free Control Surface row, Input and Output None. Open a
test set (the cases delete clips and the tracks they make), then run
`python tools/live_test.py --test-set`, or name cases: `slower faster
cancel redo delete delete_quick layer early_close knobs`. `--state` prints what Live has.

`powershell -ExecutionPolicy Bypass -File tools\restart_live.ps1` restarts Live
to load script changes, with nobody at the PC: it answers No to Live's "recover
your work?" and waits for LiveProbe. It ends Live without saving.

`python tools/arrangement_test.py --test-set` runs FirstLoop with Arrangement
Record on and reads the arrangement back (which clips, the gaps, the tempo
change): `takes layer other_track no_grid`. The `live_*` and `lanes` cases
try Live on its own, without FirstLoop, to find out how Arrangement Record
behaves; they are how the Live behaviour noted in FirstLoop.py was found.
It deletes the arrangement's clips before each case.
