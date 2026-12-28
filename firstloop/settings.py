# FirstLoop settings: the defaults, the settings file and how it is checked.
#
# Used by FirstLoop.py inside Live and by panel.py outside it, so this file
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
# FirstLoop writes what it is doing here; panel.py shows it
STATUS_PATH = os.path.join(tempfile.gettempdir(), 'FirstLoop', 'status.json')

# what a pad can do; LOOPING_ROLES are the looping itself, the rest helpers
ROLES = ('loop', 'loop_now', 'redo', 'save_section', 'section',
         'undo', 'mute', 'prev_track', 'next_track', 'stop_clips', 'metronome', 'tempo_reset', 'tempo_undo')
LOOPING_ROLES = ('loop', 'loop_now', 'redo', 'save_section', 'section')
ROLE_NAMES = {
    'loop': 'Loop',
    'loop_now': 'Loop now',
    'redo': 'Redo',
    'save_section': 'Save section',
    'section': 'Section',
    'undo': 'Undo',
    'mute': 'Mute selected track',
    'prev_track': 'Select track to the left',
    'next_track': 'Select track to the right',
    'stop_clips': 'Stop all clips',
    'metronome': 'Metronome on/off',
    'tempo_reset': "Back to the first loop's tempo",
    'tempo_undo': "Undo the first loop's tempo change",
}

# what a knob can do
KNOB_ROLES = ('tempo', 'volume', 'send_a', 'send_b', 'pitch', 'macro')
KNOB_NAMES = {
    'tempo': 'Tempo',
    'volume': 'Volume (selected track)',
    'send_a': 'Send A (selected track)',
    'send_b': 'Send B (selected track)',
    'pitch': 'Pitch of the loop',
    'macro': 'Macro 1 (selected track)',
}

BANKS = 'ABC'

# the Stream Deck Pedal's pedals, left to right; a pedal can do what a pad
# does, except launch a section
PEDAL_KEYS = ('P1', 'P2', 'P3')
PEDAL_NAMES = {'P1': 'left', 'P2': 'middle', 'P3': 'right'}
PEDAL_ROLES = tuple(r for r in ROLES if r != 'section')

# MPD218 pads (factory preset). The Pad Bank button switches between A, B
# and C; the MPD218 then sends other notes for the same pads, so each bank
# can do different things. Pads are named by bank and number, A1-C16:
#   13  14  15  16
#    9  10  11  12
#    5   6   7   8
#    1   2   3   4
# Bank C is left free for playing an instrument or drum rack with the pads.
DEFAULTS = {
    'trigger_type': 'note',     # 'note' (pads, keys) or 'cc' (buttons sending CC)
    'channel': 10,              # 1-16; MPD218 pads send on channel 10
    'pads': dict([('A16', 'loop'), ('A14', 'loop_now'), ('A15', 'redo'), ('A13', 'save_section')]
                 + [('A%d' % n, 'section') for n in range(1, 9)]
                 + [('B16', 'undo'), ('B15', 'mute'), ('B13', 'prev_track'), ('B14', 'next_track'),
                    ('B12', 'tempo_reset'), ('B11', 'metronome'), ('B10', 'tempo_undo'), ('B9', 'stop_clips')]),
    # the six knobs, K1-K6, on control banks A, B and C
    'knobs': {'A1': 'tempo', 'A2': 'volume', 'A3': 'send_a', 'A4': 'send_b',
              'A5': 'pitch', 'A6': 'macro'},
    # the Stream Deck Pedal: P1-P3 are left, middle, right
    'pedals': {'P1': 'loop_now', 'P2': 'loop'},
    'knob_mode': 'absolute',    # what the knobs send: 'absolute' (0-127) or 'relative' (steps)
    'knob_channel': 1,          # 1-16; MPD218 knobs send on channel 1
    # the CC each knob sends: K1-K6 on bank A, then B, then C (MPD218 factory preset)
    'knob_ccs': [3, 9, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27],
    'bars': 4,                  # how many bars the first loop counts as
    'bpm_min': 80.0,            # if the tempo lands outside this range,
    'bpm_max': 160.0,           # the bar count is halved or doubled
    'align_grid': True,         # move the bar grid so bar 1 = where you closed the loop
    'cancel_under_seconds': 1.0,  # a second press sooner than this cancels the take
    'seam_ms': 80,              # a MIDI hit this close before a later loop's start moves onto it, and the same hit again at its end goes (0: off)
    'relaunch_in_step': True,   # a loop launched again starts where it would be had it never stopped
    'new_track_for_layers': True,  # a loop on a track already playing one goes on a copy
    'name_in_live': True,       # mark the tempo-setting clip, number the layer tracks
    'open_panel_with_live': True,  # open panel.py's window when Live starts; it closes with Live
}

# changing these only takes effect when Live restarts
RESTART_KEYS = ('trigger_type', 'channel', 'pads', 'knob_channel', 'knob_ccs')

_CHOICES = {
    'trigger_type': ('note', 'cc'),
    'knob_mode': ('absolute', 'relative'),
}

_RANGES = {
    'channel': (1, 16),
    'knob_channel': (1, 16),
    'bars': (1, 64),
    'bpm_min': (20.0, 999.0),
    'bpm_max': (20.0, 999.0),
    'cancel_under_seconds': (0.0, 5.0),
    'seam_ms': (0, 250),
}


def pad_key(key):
    """'A16' -> ('A', 16); None if key is not a pad name. A bare number is
    a pad on bank A (settings files from before the banks)."""
    key = str(key).strip().upper()
    bank, num = (key[:1], key[1:]) if key[:1] in BANKS else ('A', key)
    if not num.isdigit():
        return None
    n = int(num)
    return (bank, n) if 1 <= n <= 16 else None


def knob_key(key):
    """'A3' -> ('A', 3); None if key is not a knob name."""
    key = str(key).strip().upper()
    if key[:1] not in BANKS or not key[1:].isdigit():
        return None
    n = int(key[1:])
    return (key[:1], n) if 1 <= n <= 6 else None


def sort_key(key):
    """Bank A first, then by number: A1, A2, ..., B1, ..."""
    bank, n = pad_key(key)
    return BANKS.index(bank), n


def section_pads(pads):
    """Section pads in bank and pad order: the first is section 1."""
    return sorted((p for p, role in pads.items() if role == 'section'), key=sort_key)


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
        if key == 'pedals':
            pedals, pedal_problems = _check_pedals(value)
            problems += pedal_problems
            if pedals is not None:
                out['pedals'] = pedals
            continue
        if key == 'knobs':
            knobs, knob_problems = _check_knobs(value)
            problems += knob_problems
            if knobs is not None:
                out['knobs'] = knobs
            continue
        if key == 'knob_ccs':
            if (isinstance(value, list) and len(value) == 18
                    and all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 127 for v in value)):
                out[key] = list(value)
            else:
                problems.append('knob_ccs must be 18 CC numbers 0-127 (K1-K6 on banks A, B, C)')
            continue
        if key in _CHOICES:
            if value in _CHOICES[key]:
                out[key] = value
            else:
                problems.append('%s must be %s' % (key, ' or '.join('"%s"' % c for c in _CHOICES[key])))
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
        return None, ['pads must map pad names (A1-C16) to roles']
    pads, problems = {}, []
    for pad, role in value.items():
        key = pad_key(pad)
        if key is None:
            problems.append('pad "%s" is not a pad name A1-C16' % pad)
        elif role not in ROLES:
            problems.append('pad %s%d: unknown role "%s"' % (key + (role,)))
        else:
            pads['%s%d' % key] = role
    return pads, problems


def _check_pedals(value):
    if not isinstance(value, dict):
        return None, ['pedals must map pedal names (P1-P3) to what they do']
    pedals, problems = {}, []
    for pedal, role in value.items():
        key = str(pedal).strip().upper()
        if key not in PEDAL_KEYS:
            problems.append('pedal "%s" is not a pedal name P1-P3' % pedal)
        elif role == 'section':
            problems.append('pedal %s: a pedal can\'t launch a section' % key)
        elif role not in PEDAL_ROLES:
            problems.append('pedal %s: unknown role "%s"' % (key, role))
        else:
            pedals[key] = role
    return pedals, problems


def _check_knobs(value):
    if not isinstance(value, dict):
        return None, ['knobs must map knob names (A1-C6) to what they do']
    knobs, problems = {}, []
    for knob, role in value.items():
        key = knob_key(knob)
        if key is None:
            problems.append('knob "%s" is not a knob name A1-C6' % knob)
        elif role not in KNOB_ROLES:
            problems.append('knob %s%d: unknown role "%s"' % (key + (role,)))
        else:
            knobs['%s%d' % key] = role
    return knobs, problems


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
