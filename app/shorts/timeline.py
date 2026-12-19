"""Maps between source time and output time after pauses have been cut out."""
from __future__ import annotations

from typing import List, Sequence, Tuple

Range = Tuple[float, float]


class TimeMap:
    def __init__(self, ranges: Sequence[Range]) -> None:
        self.ranges: List[Range] = [(a, b) for a, b in ranges if b > a]
        if not self.ranges:
            raise ValueError("At least one non-empty range is required.")
        self._out: List[float] = []
        total = 0.0
        for a, b in self.ranges:
            self._out.append(total)
            total += b - a
        self.duration = total

    @property
    def cuts(self) -> List[float]:
        """Output times where two ranges meet (jump cuts)."""
        return self._out[1:]

    def to_out(self, src: float) -> float:
        """Output time of a source moment; moments inside a removed pause map to the cut."""
        for (a, b), out in zip(self.ranges, self._out):
            if src < a:
                return out
            if src <= b:
                return out + src - a
        return self.duration

    def to_src(self, out: float) -> float:
        for (a, b), start in zip(reversed(self.ranges), reversed(self._out)):
            if out >= start:
                return min(b, a + out - start)
        return self.ranges[0][0]
