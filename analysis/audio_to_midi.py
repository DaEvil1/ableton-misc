"""Transcribe Ableton audio recordings to MIDI-like data for analysis.

Walks SRC recursively for audio (wav/aif/aiff/flac/mp3), skipping Backup folders
and the OUT folder, and writes to OUT/<project>/:
  <file>.mid          basic-pitch transcription (notes + pitch bends)
  <file>.notes.csv    the same notes as a table: start/end (s), MIDI pitch,
                      note name, strength
  <file>.pitch.csv    (voice/mic files only) continuous pitch curve from pYIN:
                      time, Hz, nearest note, cents off, voiced probability
plus OUT/summary.csv with duration, note count, range and an estimated key.

Categories (from the file name): piano (FP-90X, S61, Microlab), voice (Mic),
drums (Drum...) and other. Drum recordings are skipped unless --include-drums.
Already-transcribed files are skipped unless --force.

Run with the basic-pitch venv:
  %USERPROFILE%\\.venvs\\basic-pitch\\Scripts\\python.exe -I audio_to_midi.py SRC OUT
"""
import csv
import logging
import os
import re
import sys
import time
import warnings

warnings.filterwarnings('ignore')
logging.disable(logging.WARNING)

import numpy as np  # noqa: E402

AUDIO_EXT = ('.wav', '.aif', '.aiff', '.flac', '.mp3')
NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']

# Krumhansl-Kessler key profiles
MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])

SETTINGS = {
    'piano': dict(onset_threshold=0.5, frame_threshold=0.3, minimum_note_length=58),
    'voice': dict(onset_threshold=0.6, frame_threshold=0.4, minimum_note_length=100,
                  minimum_frequency=65, maximum_frequency=1100, multiple_pitch_bends=False),
    'other': dict(onset_threshold=0.5, frame_threshold=0.3, minimum_note_length=58),
    'drums': dict(onset_threshold=0.5, frame_threshold=0.3, minimum_note_length=58),
}


def category(name):
    n = name.lower()
    if 'drum' in n:
        return 'drums'
    if 'mic' in n:
        return 'voice'
    if any(k in n for k in ('fp-90', 'fp90', 's61', 'microlab', 'piano')):
        return 'piano'
    return 'other'


def note_name(p):
    return f'{NAMES[int(p) % 12]}{int(p) // 12 - 1}'


def estimate_key(notes):
    """notes: list of (start, end, pitch, strength). Weighted by duration."""
    hist = np.zeros(12)
    for s, e, p, a in notes:
        hist[int(p) % 12] += (e - s) * a
    if hist.sum() == 0:
        return '', 0.0
    best = ('', -2.0)
    for i in range(12):
        for prof, mode in ((MAJOR, 'major'), (MINOR, 'minor')):
            r = np.corrcoef(hist, np.roll(prof, i))[0, 1]
            if r > best[1]:
                best = (f'{NAMES[i]} {mode}', r)
    return best[0], round(float(best[1]), 2)


def pitch_curve(path, out_csv):
    import librosa
    y, sr = librosa.load(path, sr=22050, mono=True)
    hop = 256
    f0, voiced, prob = librosa.pyin(y, fmin=65, fmax=1100, sr=sr, hop_length=hop,
                                    frame_length=2048)
    times = librosa.times_like(f0, sr=sr, hop_length=hop)
    with open(out_csv, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['time_s', 'hz', 'note', 'cents_off', 'voiced_prob'])
        for t, hz, v, p in zip(times, f0, voiced, prob):
            if not v or np.isnan(hz) or p < 0.3:
                continue
            midi = 69 + 12 * np.log2(hz / 440.0)
            r = int(round(midi))
            w.writerow([f'{t:.3f}', f'{hz:.2f}', note_name(r), int(round((midi - r) * 100)),
                        f'{p:.2f}'])


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if len(args) != 2:
        print(__doc__)
        sys.exit(1)
    src, out = map(os.path.abspath, args)
    force = '--force' in sys.argv
    include_drums = '--include-drums' in sys.argv

    from basic_pitch import ICASSP_2022_MODEL_PATH
    from basic_pitch.inference import Model, predict
    model = Model(ICASSP_2022_MODEL_PATH)

    files = []
    for dirpath, dirnames, filenames in os.walk(src):
        ap = os.path.abspath(dirpath)
        if ap.startswith(out) or os.path.basename(ap).lower() == 'midi export':
            dirnames[:] = []
            continue
        dirnames[:] = sorted(d for d in dirnames if d.lower() != 'backup')
        for fn in sorted(filenames):
            if fn.lower().endswith(AUDIO_EXT):
                files.append(os.path.join(dirpath, fn))

    summary_path = os.path.join(out, 'summary.csv')
    old = {}
    if os.path.exists(summary_path) and not force:
        with open(summary_path, encoding='utf-8-sig') as f:
            for r in csv.DictReader(f):
                old[r['source']] = r
    rows = []
    t_all = time.time()
    for i, path in enumerate(files, 1):
        rel = os.path.relpath(path, src)
        project = rel.split(os.sep)[0] if os.sep in rel else '(top level)'
        project = re.sub(r' Project$', '', project)
        base = os.path.splitext(os.path.basename(path))[0]
        cat = category(base)
        dest = os.path.join(out, project)
        mid_path = os.path.join(dest, base + '.mid')
        if cat == 'drums' and not include_drums:
            rows.append(dict(project=project, file=base, category=cat, status='skipped (drums)',
                             source=rel))
            continue
        if rel in old and os.path.exists(mid_path) and not force:
            rows.append(old[rel])
            continue
        os.makedirs(dest, exist_ok=True)
        t = time.time()
        try:
            _, midi, events = predict(path, model, **SETTINGS[cat])
            midi.write(mid_path)
            notes = sorted((float(s), float(e), int(p), float(a)) for s, e, p, a, *_ in events)
            with open(os.path.join(dest, base + '.notes.csv'), 'w', newline='',
                      encoding='utf-8') as f:
                w = csv.writer(f)
                w.writerow(['start_s', 'end_s', 'midi_pitch', 'note', 'strength'])
                for s, e, p, a in notes:
                    w.writerow([f'{s:.3f}', f'{e:.3f}', p, note_name(p), f'{a:.2f}'])
            if cat == 'voice':
                pitch_curve(path, os.path.join(dest, base + '.pitch.csv'))
            import librosa
            dur = librosa.get_duration(path=path)
            key, conf = estimate_key(notes)
            ps = [n[2] for n in notes]
            rows.append(dict(
                project=project, file=base, category=cat, status='ok',
                duration_s=round(dur, 1), notes=len(notes),
                lowest=note_name(min(ps)) if ps else '', highest=note_name(max(ps)) if ps else '',
                est_key=key, key_confidence=conf, source=rel))
            print(f'[{i}/{len(files)}] {rel}  ({cat}, {len(notes)} notes, {key}, '
                  f'{time.time() - t:.1f}s)', flush=True)
        except Exception as e:
            rows.append(dict(project=project, file=base, category=cat, status=f'error: {e}',
                             source=rel))
            print(f'[{i}/{len(files)}] !! {rel}: {e}', flush=True)

    fields = ['project', 'file', 'category', 'status', 'duration_s', 'notes', 'lowest',
              'highest', 'est_key', 'key_confidence', 'source']
    with open(summary_path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)
    print(f'\nDone in {time.time() - t_all:.0f}s -> {out}')


if __name__ == '__main__':
    main()
