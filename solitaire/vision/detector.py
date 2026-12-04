"""YOLO card detector: screen image in, labelled boxes out (in image pixels).

Fallback (vision.fallback_conf): boxes between fallback_conf and conf_threshold are kept
when no confident box overlaps them. The challenger bonus makes its cards shimmer (the
Pick a Suit suit, every game), and the model scores those low: 2026-12-04 a shimmering
6d alone in column 1 read at 0.40, the column looked empty, and the solver kept moving
a King onto it. A weak box can fill a gap but never outvote a confident one."""
from pathlib import Path

from dataclasses import replace

import cv2
import numpy as np
from ultralytics import YOLO

from solitaire.config import load_settings, repo_path
from solitaire.vision.detection import Detection


class CardDetector:
    def __init__(self, weights: str | Path | None = None, conf: float | None = None):
        vision = load_settings()["vision"]
        self.model = YOLO(str(repo_path(weights or vision["weights"])))
        self.conf = conf if conf is not None else vision["conf_threshold"]
        self.imgsz = vision["imgsz"]
        self.fallback = min(vision.get("fallback_conf", self.conf), self.conf)
        self.overlap = vision.get("fallback_max_overlap", 0.3)

    def detect(self, image: np.ndarray | str | Path) -> list[Detection]:
        """Accepts a BGR array (OpenCV convention) or an image path."""
        result = self.model.predict(
            image if isinstance(image, np.ndarray) else str(image),
            imgsz=self.imgsz, conf=self.fallback, verbose=False,
            agnostic_nms=True,  # one label per box: overlapping guesses of different cards collapse
        )[0]
        names = result.names
        dets = [
            Detection(names[int(c)], float(p), *map(float, xyxy))
            for xyxy, c, p in zip(result.boxes.xyxy.tolist(),
                                  result.boxes.cls.tolist(),
                                  result.boxes.conf.tolist())
        ]
        dets = keep_confident(dets, self.conf, self.overlap)
        if isinstance(image, np.ndarray):
            dets = [replace(d, shimmer=shimmer_score(image, d)) if not d.is_facedown else d for d in dets]
        return dets


def shimmer_score(image: np.ndarray, d: Detection) -> float:
    """Share of pixels in the box that are colourful and not red: the bonus suit's rainbow
    background. Plain cards are white with red or black glyphs (live: <= 0.07); shimmering
    ones 0.14-0.55, though a thin covered strip can measure as low as a plain card."""
    x1, y1, x2, y2 = (int(round(v)) for v in (d.x1_px, d.y1_px, d.x2_px, d.y2_px))
    box = image[max(0, y1):y2, max(0, x1):x2]
    if box.size == 0:
        return 0.0
    h, s, v = cv2.split(cv2.cvtColor(box, cv2.COLOR_BGR2HSV))
    return float(((s > 35) & (v > 120) & (h >= 15) & (h <= 165)).mean())


def overlap(a: Detection, b: Detection) -> float:
    """Intersection over the smaller box (a strip under a card counts as overlapping it)."""
    w = min(a.x2_px, b.x2_px) - max(a.x1_px, b.x1_px)
    h = min(a.y2_px, b.y2_px) - max(a.y1_px, b.y1_px)
    if w <= 0 or h <= 0:
        return 0.0
    small = min((a.x2_px - a.x1_px) * (a.y2_px - a.y1_px), (b.x2_px - b.x1_px) * (b.y2_px - b.y1_px))
    return w * h / small


def keep_confident(dets: list[Detection], conf: float, max_overlap: float) -> list[Detection]:
    """Every box >= conf, plus weaker ones that overlap none of those."""
    strong = [d for d in dets if d.conf >= conf]
    weak = [d for d in dets if d.conf < conf and all(overlap(d, s) <= max_overlap for s in strong)]
    return strong + weak
