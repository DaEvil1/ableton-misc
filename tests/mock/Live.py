class _E:
    def __getattr__(self, n): return n
class Song:
    Quantization = _E(); RecordingQuantization = _E()
class MidiMap:
    MapMode = _E()
