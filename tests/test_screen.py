"""ScreenNormalizer's sticky crop. Run: python -m pytest tests"""
import numpy as np

from solitaire.capture import ScreenNormalizer
from solitaire.config import load_settings

S = load_settings()


def frame(edge_level: int) -> np.ndarray:
    """A 1600x1200 receiver frame: black bars, a 556x800 iPad picture at (522, 200)
    whose outer 60 px are `edge_level` bright (dark menus: near black)."""
    f = np.zeros((1200, 1600, 3), np.uint8)
    f[200:1000, 522:1078] = edge_level
    f[260:940, 582:1018] = 200
    return f


def test_a_dark_edged_screen_keeps_the_crop_of_a_bright_one():
    n = ScreenNormalizer(S["screen"], S["capture"])
    bright = n.normalize(frame(150))
    assert bright.aspect_ok and abs(bright.crop_raw[2] - 556) <= 2
    dark = n.normalize(frame(5))                 # edges darker than black_threshold
    assert dark.crop_raw == bright.crop_raw


def test_without_sticky_crop_the_dark_screen_shrinks():
    n = ScreenNormalizer(S["screen"], {**S["capture"], "sticky_crop": False})
    bright = n.normalize(frame(150))
    assert n.normalize(frame(5)).crop_raw[2] < bright.crop_raw[2] - 50
