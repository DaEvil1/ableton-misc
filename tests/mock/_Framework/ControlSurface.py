# Minimal stand-ins for the parts of Live's _Framework that firstloop uses.
import contextlib
class ControlSurface:
    def __init__(self, c): self._c = c; self.msgs = []; self.sched = []; self.polls = []
    def component_guard(self): return contextlib.nullcontext()
    def song(self): return self._c.song
    def show_message(self, t): self.msgs.append(t)
    def log_message(self, t): self.logs = getattr(self, 'logs', []) + [t]
    def schedule_message(self, d, cb, p=None):
        # FirstLoop's settings/status poll reschedules itself forever, so it is
        # kept apart and only run by run_polls()
        (self.polls if getattr(cb, '__name__', '') == 'poll' else self.sched).append((cb, p))
    def run_scheduled(self):
        while self.sched:
            cb, p = self.sched.pop(0)
            cb(p) if p is not None else cb()   # exactly like Live
    def run_polls(self):
        polls, self.polls = self.polls, []
        for cb, p in polls:
            cb(p) if p is not None else cb()
    def disconnect(self): pass
