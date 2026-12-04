"""Notices when the mirrored picture stops being the live iPad screen (README §3.5).

Three ways the mirror drops, and what each looks like in the raw capture frame:
  lost    the source can't give a frame at all (receiver window closed or minimised,
          capture device gone): `grab` raises
  black   the receiver shows a black picture (AirPlay disconnected)
  frozen  the picture stops changing. The game's timer ticks every second, so a live
          game is never pixel-still for long; a frozen frame is the receiver holding the
          last picture after the stream stopped. It is the dangerous one: the frozen board
          looks valid and stable, so every tap would look like a miss and get retried
          blind on the real iPad.

MirrorWatch wraps the frame source: every grab goes through it, and `problem` says
what is wrong (None = live). `check()` grabs one frame just to look. The game loop
checks before touching the screen and when a move seems not to have registered, and
pauses instead of tapping (settings: `mirror:`).
"""
import time
from typing import Callable

import cv2
import numpy as np


class MirrorWatch:
    def __init__(self, source, cfg: dict, black_threshold: int = 20,
                 clock: Callable[[], float] = time.monotonic):
        self.source = source
        self.enabled: bool = cfg.get("watch", True)
        self.black_threshold = black_threshold
        self.black_fraction: float = cfg["black_fraction"]
        self.frozen_after_s: float | None = cfg.get("frozen_after_s")
        self.change_level: int = cfg["change_level"]
        self.min_changed_px: int = cfg["min_changed_px"]
        self.scale: float = cfg["scale"]
        self.clock = clock
        self.problem: str | None = None
        self.kind: str | None = None        # "lost" | "black" | "frozen" | None
        self._last: np.ndarray | None = None
        self._last_change: float | None = None

    def grab(self) -> np.ndarray | None:
        """The source's next frame, or None when it has none (then `problem` says why)."""
        try:
            frame = self.source.grab()
        except Exception as e:   # noqa: BLE001 - any source failure means no picture
            self.problem, self.kind = f"no picture from the mirror ({e})", "lost"
            self._last = None
            return None
        self.update(frame)
        return frame

    def check(self) -> str | None:
        """Grab a frame only to look at it; returns `problem`."""
        self.grab()
        return self.problem

    def update(self, frame: np.ndarray) -> str | None:
        """Look at one raw frame; sets and returns `problem`."""
        if not self.enabled:
            self.problem = self.kind = None
            return None
        now = self.clock()
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
        small = cv2.resize(gray, None, fx=self.scale, fy=self.scale, interpolation=cv2.INTER_AREA)

        if self._last is None or self._last.shape != small.shape or self._changed(small):
            self._last_change = now
        self._last = small

        if (small > self.black_threshold).mean() < self.black_fraction:
            self.problem, self.kind = "the mirror shows a black picture (AirPlay disconnected?)", "black"
        elif self.frozen_after_s is not None and now - self._last_change >= self.frozen_after_s:
            self.problem = (f"the mirror picture hasn't changed for {now - self._last_change:.0f} s "
                            "(the game timer should tick every second; mirror frozen?)")
            self.kind = "frozen"
        else:
            self.problem = self.kind = None
        return self.problem

    def _changed(self, small: np.ndarray) -> bool:
        diff = cv2.absdiff(small, self._last)
        return int(np.count_nonzero(diff > self.change_level)) >= self.min_changed_px

    def close(self):
        self.source.close()
