# ableton-misc

Tooling around live looping and improvising in Ableton Live 12.

| Folder | What | Runs in |
| --- | --- | --- |
| [firstloop/](firstloop/) | MPD218 looping controller: first loop sets the tempo, redo, layers on new tracks, section pads, helper pads on bank B, knobs for tempo, volume, sends, pitch and a macro | Live itself (a Remote Script) |
| [firstloop/panel.py](firstloop/panel.py) | Panel for FirstLoop: live pad map and settings. Opens with Live and closes with it, or use the FirstLoop shortcut | any Python 3: `pythonw firstloop\panel.py` |
| [analysis/](analysis/) | MIDI export, audio transcription and offline mixdowns of finished sets | a Python 3 venv, see `analysis/requirements.txt` |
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
