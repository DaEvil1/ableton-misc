# analysis

Tools for looking at the Ableton sets after a jam: MIDI export, audio
transcription and offline mixdowns. They read the sets and write into
folders you choose (normally the Dropbox Ableton folder's "MIDI Export",
"Audio Transcriptions" and "Mixdowns").

Set up a Python environment once (the one in use is `%USERPROFILE%\.venvs\basic-pitch`):

    python -m venv %USERPROFILE%\.venvs\basic-pitch
    %USERPROFILE%\.venvs\basic-pitch\Scripts\pip install -r requirements.txt

Then run a script with it:

    %USERPROFILE%\.venvs\basic-pitch\Scripts\python.exe -I <script> ...

render_sets.py also needs ffmpeg (on PATH, or under the user's AppData).

```
als_midi_export.py  SRC OUT [--include-backups]
    Writes, for each .als under SRC: <set>.mid (arrangement, with the tempo
    map), <set> - takes.mid (take lanes), session clips\*.mid, and OUT\summary.csv.
    Tip: use a fresh OUT folder, then copy the set's folder into "MIDI Export",
    so the existing summary.csv isn't overwritten.

audio_to_midi.py  SRC OUT [--include-drums] [--force]
    Transcribes recorded audio (FP-90X, mic, ...) to notes with basic-pitch:
    <file>.mid, <file>.notes.csv and, for mic files, <file>.pitch.csv.

render_sets.py  SRC OUT [--only TEXT] [--no-plugins] [--force] [--jobs 4]
                [--max-editor-secs 120] [--tempo-map "beat:bpm,beat:bpm"]
    Renders each set's arrangement to OUT\<set>.mp3: audio clips plus MIDI
    tracks through their saved Komplete Kontrol presets (a plugin window opens
    briefly per MIDI track). Follows tempo automation, including the jump the
    Looper makes with "Set & Follow Song Tempo". Ableton effects, returns and
    native instruments are not included. The mix is peak-normalised, so quiet
    FP-90X recordings can end up buried under loud drums. If a few moments are
    more than 9 dB above the song's loud parts (e.g. a bump on a mic boosted
    +27.8 dB in weirdo), they are limited instead of turning the whole mix down.
    Utility devices on each track and its groups are applied (gain, balance,
    mute); other Ableton devices are not.
    --extra "FILE|ANCHOR|START|END[|GAIN]" loops an audio file into the mix
    between two arrangement beats, phase counted from ANCHOR. Use it to put
    back a Looper that played but was never recorded, e.g. for 02_02_2026_layered:
      --only layered --extra "Samples\Recorded\Looper Drum - Dusty 0005 [2026-12-02 225128].wav|265.37|265.37|640"
    Resampling: if the set has an audio track with its input set to
    "Resampling" (a recording of Ableton's own output) covering at least 90%
    of the arrangement, that recording is used as the mixdown as it is, with
    the Looper, returns and all effects included. Otherwise it's left out so
    it doesn't double the mix. --no-resampling renders the tracks instead.
    --jobs N renders N MIDI tracks at once, each in its own process with its own
    plugin window (default 4). Each running track needs a temporary stem file
    of about 21 MB per minute of song, plus the instrument's RAM. --jobs 1 is
    the old one-at-a-time behaviour.
```

## History

Changes on 2 Dec 2026: the MIDI export no longer turns a tempo jump into a slow
ramp, the renderer follows the tempo map instead of using one tempo, and MIDI
tracks render in parallel (--jobs).
Changes on 3 Dec 2026: Utility is applied, --extra added, outlier peaks are
limited; every mixdown in Mixdowns was re-rendered with these.
Changes on 6 Dec 2026: a Resampling track is used as the mixdown when present.
Moved into this repository on 6 Dec 2026 (before that: Dropbox\Music\Ableton\tools).
