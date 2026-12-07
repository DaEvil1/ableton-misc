KNOBS = {}
class EncoderElement:
    def __init__(self, typ, ch, cc, mode): self.ch = ch; self.cc = cc; self.l = None
    def add_value_listener(self, f): self.l = f; KNOBS[self.cc] = self
    def remove_value_listener(self, f): self.l = None
