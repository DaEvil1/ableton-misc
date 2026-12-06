# FirstLoop settings: the defaults, the settings file and how it is checked.
#
# Used by FirstLoop.py inside Live and by panel.pyw outside it, so this file
# must stay plain Python with nothing from Live.
#
# settings.json (next to this file, not in git) holds only what you changed;
# anything missing or invalid falls back to the default below. FirstLoop
# reloads it within a second of a change. The pad layout, MIDI channel and
# trigger type are only read when Live starts.

import json
import os
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_PATH = os.path.join(HERE, 'settings.json')
# FirstLoop writes what it is doing here; panel.pyw shows it
STATUS_PATH = os.path.join(tempfile.gettempdir(), 'FirstLoop', 'status.json')

ROLES = ('loop', 'redo', 'save_section', 'section')
ROLE_NAMES = {
    'loop': 'Loop',
    'redo': 'Redo',
    'save_section': 'Save section',
    'section': 'Section',
}

# MPD218 pads (factory preset), the same on banks A, B and C:
#   13  14  15  16
#    9  10  11  12
#    5   6   7   8
#    1   2   3   4
DEFAULTS = {
    'trigger_type': 'note',     # 'note' (pads, keys) or 'cc' (buttons sending CC)
    'channel': 10,              # 1-16; MPD218 pads send on channel 10
    'pads': dict([('16', 'loop'), ('15', 'redo'), ('13', 'save_section')]
                 + [(str(n), 'section') for n in range(1, 9)]),
    'bars': 4,                  # how many bars the first loop counts as
    'bpm_min': 80.0,            # if the tempo lands outside this range,
    'bpm_max': 160.0,           # the bar count is halved or doubled
    'align_grid': True,         # move the bar grid so bar 1 = where you closed the loop
    'cancel_under_seconds': 1.0,  # a second press sooner than this cancels the take
    'new_track_for_layers': True,  # a loop on a track already playing one goes on a copy
    'name_in_live': True,       # mark the tempo-setting clip, number the layer tracks
    'open_panel_with_live': True,  # open panel.py's window when Live starts; it closes with Live
}

# changing these only takes effect when Live restarts
RESTART_KEYS = ('trigger_type', 'channel', 'pads')

_RANGES = {
    'channel': (1, 16),
    'bars': (1, 64),
    'bpm_min': (20.0, 999.0),
    'bpm_max': (20.0, 999.0),
    'cancel_under_seconds': (0.0, 5.0),
}


def section_pads(pads):
    """Section pads in pad order: the first is section 1."""
    return sorted(int(p) for p, role in pads.items() if role == 'section')


def check(raw):
    """Return (settings, problems): raw merged over the defaults, with every
    missing or invalid value replaced by its default."""
    out = json.loads(json.dumps(DEFAULTS))     # deep copy
    problems = []
    if not isinstance(raw, dict):
        return out, ['the settings file does not hold a JSON object']
    for key, value in raw.items():
        if key not in DEFAULTS:
            problems.append('unknown setting "%s" ignored' % key)
            continue
        default = DEFAULTS[key]
        if key == 'pads':
            pads, pad_problems = _check_pads(value)
            problems += pad_problems
            if pads is not None:
                out['pads'] = pads
            continue
        if key == 'trigger_type':
            if value in ('note', 'cc'):
                out[key] = value
            else:
                problems.append('trigger_type must be "note" or "cc"')
            continue
        if isinstance(default, bool):
            if isinstance(value, bool):
                out[key] = value
            else:
                problems.append('%s must be true or false' % key)
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            problems.append('%s must be a number' % key)
            continue
        if isinstance(default, int) and value != int(value):
            problems.append('%s must be a whole number' % key)
            continue
        lo, hi = _RANGES[key]
        if not lo <= value <= hi:
            problems.append('%s must be between %s and %s' % (key, lo, hi))
            continue
        out[key] = type(default)(value)
    if out['bpm_min'] >= out['bpm_max']:
        problems.append('the lowest tempo must be below the highest; using %g-%g'
                        % (DEFAULTS['bpm_min'], DEFAULTS['bpm_max']))
        out['bpm_min'], out['bpm_max'] = DEFAULTS['bpm_min'], DEFAULTS['bpm_max']
    return out, problems


def _check_pads(value):
    if not isinstance(value, dict):
        return None, ['pads must map pad numbers to roles']
    pads, problems = {}, []
    for pad, role in value.items():
        try:
            n = int(pad)
        except (TypeError, ValueError):
            n = 0
        if not 1 <= n <= 16:
            problems.append('pad "%s" is not a pad number 1-16' % pad)
        elif role not in ROLES:
            problems.append('pad %d: unknown role "%s"' % (n, role))
        else:
            pads[str(n)] = role
    return pads, problems


def load(path=None):
    """Return (settings, problems) from the settings file; the defaults if
    there is none."""
    path = path or SETTINGS_PATH
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
    except FileNotFoundError:
        return check({})
    except (OSError, ValueError) as e:
        settings, _ = check({})
        return settings, ['could not read %s: %s' % (os.path.basename(path), e)]
    return check(raw)


def changed_from_defaults(settings):
    return dict((k, v) for k, v in settings.items() if DEFAULTS.get(k) != v)


def save(settings, path=None):
    """Write only what differs from the defaults, replacing the file in one go."""
    path = path or SETTINGS_PATH
    write_json(path, changed_from_defaults(settings))


def write_json(path, data):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, sort_keys=True)
    # Windows refuses to replace a file another program is reading right
    # then (the panel, several times a second); that only lasts a moment
    for attempt in range(3):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 2:
                raise
            time.sleep(0.003)


def mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None
