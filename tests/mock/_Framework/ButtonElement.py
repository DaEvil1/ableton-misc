REG = {}
class ButtonElement:
    def __init__(self, mom, typ, ch, num): self.typ = typ; self.ch = ch; self.num = num; self.l = None
    def message_type(self): return self.typ
    def message_channel(self): return self.ch
    def message_identifier(self): return self.num
    def add_value_listener(self, f): self.l = f; REG[self.num] = self
    def remove_value_listener(self, f): self.l = None
