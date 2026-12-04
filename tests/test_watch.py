"""MirrorWatch: black, frozen and lost mirror pictures. Run: python -m pytest tests"""
import numpy as np

from solitaire.capture.watch import MirrorWatch
from solitaire.config import load_settings

CFG = load_settings()["mirror"]


class Frames:
    def __init__(self, frames):
        self.frames = list(frames)

    def grab(self):
        f = self.frames.pop(0)
        if isinstance(f, Exception):
            raise f
        return f

    def close(self):
        pass


def screen(timer: int = 0) -> np.ndarray:
    img = np.full((240, 160, 3), 90, np.uint8)
    img[10:20, 10 + timer % 5 * 10:20 + timer % 5 * 10] = 255     # a ticking "timer"
    return img


def watch(frames, cfg=CFG):
    t = [0.0]
    w = MirrorWatch(Frames(frames), cfg, clock=lambda: t[0])
    return w, t


def test_live_picture_is_fine():
    w, t = watch([screen(i) for i in range(10)])
    for _ in range(10):
        assert w.grab() is not None and w.problem is None
        t[0] += 1.0


def test_black_picture():
    w, _ = watch([np.zeros((240, 160, 3), np.uint8)])
    w.grab()
    assert "black" in w.problem


def test_frozen_picture_after_frozen_after_s_then_live_again():
    still = screen(0)
    w, t = watch([still] * 6 + [screen(1)])
    for _ in range(6):
        w.grab()
        t[0] += 1.0
    assert "hasn't changed" in w.problem
    w.grab()
    assert w.problem is None


def test_frozen_check_can_be_switched_off():
    w, t = watch([screen(0)] * 6, {**CFG, "frozen_after_s": None})
    for _ in range(6):
        w.grab()
        t[0] += 1.0
    assert w.problem is None


def test_lost_source():
    w, _ = watch([RuntimeError("window minimised"), screen(0)])
    assert w.grab() is None and "window minimised" in w.problem
    assert w.check() is None
