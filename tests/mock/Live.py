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
