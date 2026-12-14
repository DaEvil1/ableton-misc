# The Elgato Stream Deck Pedal, read straight from Windows inside Live.
#
# Live's Python has no ctypes, so this uses only _winapi (what subprocess
# uses) and winreg. The pedal is a HID device; Windows hands its reports to
# every program that has it open, so the Stream Deck app keeps working too.
#
# Each report is 8 bytes: 01 00 03 00 L M R 00, one byte per pedal (left,
# middle, right), 1 while it is held down. Nothing here waits: poll() is
# called from Live's timer and only looks at whether a read has finished.

import time

try:
    import _winapi
    import winreg
except ImportError:         # not Windows (or the tests): no pedal
    _winapi = winreg = None

HID_CLASS = '{4d1e55b2-f16f-11cf-88cb-001111000030}'
PEDAL_ID = 'VID_0FD9&PID_0086'      # Elgato Stream Deck Pedal
PEDALS = 3                          # left, middle, right: P1, P2, P3
RETRY_SECONDS = 2.0                 # look for the pedal again this often while it is away

_GENERIC_READ = 0x80000000
_SHARE_READ_WRITE = 3
_OPEN_EXISTING = 3
_FLAG_OVERLAPPED = 0x40000000
_IO_INCOMPLETE = 996


def pressed(before, report):
    """The pedals (1-3) that went down from `before` to this report, and the
    new state: a tuple of PEDALS booleans. Reports that aren't pedal states
    leave the state as it was."""
    if len(report) < 4 + PEDALS or report[0] != 1:
        return [], before
    now = tuple(bool(b) for b in report[4:4 + PEDALS])
    return [i + 1 for i in range(PEDALS) if now[i] and not before[i]], now


def device_paths():
    """Every Stream Deck Pedal Windows has seen, newest port or not; only
    the one plugged in now can be opened."""
    key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                         'SYSTEM\\CurrentControlSet\\Control\\DeviceClasses\\' + HID_CLASS)
    try:
        i = 0
        while True:
            try:
                name = winreg.EnumKey(key, i)
            except OSError:
                return
            i += 1
            if PEDAL_ID in name.upper():
                yield '\\\\?\\' + name[4:]      # '##?#HID#...' is '\\?\HID#...'
    finally:
        winreg.CloseKey(key)


class Pedal:
    """poll() returns the pedals pressed since the last call."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._handle = None
        self._read = None
        self._state = (False,) * PEDALS
        self._next_try = 0.0

    @property
    def connected(self):
        return self._handle is not None

    def poll(self):
        if _winapi is None:
            return []
        if self._handle is None:
            if self._clock() < self._next_try:
                return []
            self._next_try = self._clock() + RETRY_SECONDS
            if not self._open():
                return []
        out = []
        try:
            while True:         # every report that has come in since last time
                _n, err = self._read.GetOverlappedResult(False)
                if err == _IO_INCOMPLETE:
                    return out
                new, self._state = pressed(self._state, bytes(self._read.getbuffer()))
                out += new
                self._start_read()
        except OSError:
            self._read = None   # the read is over (unplugged): nothing in flight
            self.close()
            return out

    def _open(self):
        for path in device_paths():
            try:
                handle = _winapi.CreateFile(path, _GENERIC_READ, _SHARE_READ_WRITE, 0,
                                            _OPEN_EXISTING, _FLAG_OVERLAPPED, 0)
            except OSError:
                continue        # not plugged in on that port
            self._handle = handle
            self._state = (False,) * PEDALS
            try:
                self._start_read()
            except OSError:
                self.close()
                continue
            return True
        return False

    def _start_read(self):
        self._read, _err = _winapi.ReadFile(self._handle, 64, overlapped=True)

    def close(self):
        read, handle = self._read, self._handle
        self._read = self._handle = None
        if read is not None:
            # a read still in flight must finish before it is dropped, or
            # Python warns that the process may crash
            try:
                read.cancel()
                read.GetOverlappedResult(True)
            except OSError:
                pass
        if handle is not None:
            try:
                _winapi.CloseHandle(handle)
            except OSError:
                pass
