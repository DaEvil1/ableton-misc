class _E:
    def __getattr__(self, n): return n
class Song:
    Quantization = _E(); RecordingQuantization = _E()
class MidiMap:
    MapMode = _E()
class Clip:
    class WarpMarker:
        def __init__(self, beat_time=0.0, sample_time=0.0):
            self.beat_time, self.sample_time = beat_time, sample_time
class Base:
    class Timer:
        """Live's own timer; tests call tick() instead of waiting."""
        made = []
        def __init__(self, callback, interval, repeat=False):
            self.callback, self.interval, self.repeat, self.running = callback, interval, repeat, False
            Base.Timer.made.append(self)
        def start(self): self.running = True
        def stop(self): self.running = False
        def tick(self): self.callback()
