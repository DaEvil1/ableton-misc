REG = {}
class ButtonElement:
    def __init__(self, mom, typ, ch, num): self.num = num; self.l = None
    def add_value_listener(self, f): self.l = f; REG[self.num] = self
    def remove_value_listener(self, f): self.l = None
