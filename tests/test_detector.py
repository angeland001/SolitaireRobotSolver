"""CardDetector's low-confidence fallback (no model needed). Run: python -m pytest tests"""
from solitaire.vision.detection import Detection
from solitaire.vision.detector import keep_confident


def test_a_lone_weak_card_is_kept():
    # 2026-12-04: shimmering 6d alone in column 1 at 0.40
    dets = [Detection("2c", 0.94, 222, 345, 389, 573), Detection("6d", 0.40, 222, 665, 388, 895)]
    assert [d.label for d in keep_confident(dets, 0.5, 0.3)] == ["2c", "6d"]


def test_a_weak_box_on_a_confident_one_is_dropped():
    dets = [Detection("Qd", 0.90, 737, 780, 898, 1008), Detection("Qh", 0.30, 740, 785, 900, 1010)]
    assert [d.label for d in keep_confident(dets, 0.5, 0.3)] == ["Qd"]
