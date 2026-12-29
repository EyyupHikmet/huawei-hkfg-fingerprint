"""The check that a new fingerprint accepts its owner and nobody else."""


class SafetyCheck:
    NEED_MATCH = 2
    NEED_REJECT = 4
    MAX_OWN_MISSES = 4

    def __init__(self):
        self.matches = self.misses = self.rejects = 0
        self.outcome = None  # None while running, then passed/unsafe/unreliable

    @property
    def wants_own_finger(self):
        return self.matches < self.NEED_MATCH

    def instruction(self):
        if self.wants_own_finger:
            return f"Touch with the enrolled finger ({self.matches + 1} of {self.NEED_MATCH})"
        return f"Touch with a different finger ({self.rejects + 1} of {self.NEED_REJECT})"

    def record(self, matched):
        if self.outcome:
            return
        if self.wants_own_finger:
            if matched:
                self.matches += 1
            else:
                self.misses += 1
                if self.misses >= self.MAX_OWN_MISSES:
                    self.outcome = "unreliable"
        elif matched:
            self.outcome = "unsafe"
        else:
            self.rejects += 1
            if self.rejects >= self.NEED_REJECT:
                self.outcome = "passed"
