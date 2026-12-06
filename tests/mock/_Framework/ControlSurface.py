# Minimal stand-ins for the parts of Live's _Framework that firstloop uses.
import contextlib
class ControlSurface:
    def __init__(self, c): self._c = c; self.msgs = []; self.sched = []
    def component_guard(self): return contextlib.nullcontext()
    def song(self): return self._c.song
    def show_message(self, t): self.msgs.append(t)
    def log_message(self, t): self.logs = getattr(self, 'logs', []) + [t]
    def schedule_message(self, d, cb, p=None): self.sched.append((cb, p))
    def run_scheduled(self):
        while self.sched:
            cb, p = self.sched.pop(0)
            cb(p) if p is not None else cb()   # exactly like Live
    def disconnect(self): pass
