KNOBS = {}
class EncoderElement:
    def __init__(self, typ, ch, cc, mode): self.typ = typ; self.ch = ch; self.cc = cc; self.l = None
    def message_type(self): return self.typ
    def message_channel(self): return self.ch
    def message_identifier(self): return self.cc
    def add_value_listener(self, f): self.l = f; KNOBS[self.cc] = self
    def remove_value_listener(self, f): self.l = None
