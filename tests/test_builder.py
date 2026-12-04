"""StateBuilder rule-based repairs."""
from boards import board

from solitaire.state import StateBuilder


def test_card_pinned_by_its_run_is_repaired():
    # the 2026-11-23 case: 10d 9s [8d read as 9d] 7c, with 8h visible in column 3 and 9d in column 2
    s = board(["Kc", "Kh Qs Jd 10s 9d", "# 8h 7s", "Ks", "10d 9s 9d 7c"])
    StateBuilder._repair_runs(s)
    assert [str(p) for p in s.tableau[4].faceup] == ["10d", "9s", "8d", "7c"]
    assert s.repairs == [("column 5", "9d", "8d")]


def test_duplicate_becomes_its_sibling_suit():
    # shimmering Kd in column 2 read as Kh (low confidence) while the real Kh is on the waste
    from dataclasses import replace
    s = board(["8d", "# Kh", "3c"], waste="Kh")
    col = s.tableau[1]
    col.faceup[0] = replace(col.faceup[0], det=replace(col.faceup[0].det, conf=0.69))
    StateBuilder._repair_duplicates(s, 0.15)
    assert str(s.tableau[1].faceup[0]) == "Kd" and str(s.waste[0]) == "Kh"
    assert s.repairs == [("column 2", "Kh", "Kd")]


def test_duplicate_left_alone_when_sibling_is_visible():
    s = board(["Kd", "# Kh"], waste="Kh")
    StateBuilder._repair_duplicates(s, 0.15)
    assert s.repairs == []


def test_missing_waste_card_makes_the_board_invalid():
    # Foundations hold everything up to 9s; 10s Js Qs Ks are out. Stock and waste read empty.
    tops = "Kc Kd Kh 9s"
    ok = board(["# Ks", "Qs", "Js"], foundations=tops, stock=False)    # 10s is the face-down card
    StateBuilder._check_rules(ok)
    assert ok.is_valid
    missing = board(["Ks", "Qs", "Js"], foundations=tops, stock=False)  # 10s is nowhere: unrecognised
    StateBuilder._check_rules(missing)
    assert any("unaccounted" in i for i in missing.issues)


def test_duplicate_left_alone_without_a_clear_loser():
    s = board(["8d", "# Kh"], waste="Kh")      # both copies at conf 1.0 (like hand labels)
    StateBuilder._repair_duplicates(s, 0.15)
    assert s.repairs == []


def test_no_repair_when_two_cards_could_fit():
    s = board(["Kc", "Kh", "Qs", "Ks", "10d 9s 9d 7c"])   # 8d and 8h both unseen
    StateBuilder._repair_runs(s)
    assert str(s.tableau[4].faceup[2]) == "9d" and s.repairs == []


def test_no_repair_when_neighbours_disagree():
    s = board(["Kc", "Kh", "Qs", "Ks", "10d 9s 9d 6c"])   # 10d .. 6c can't bracket one card
    StateBuilder._repair_runs(s)
    assert s.repairs == []


def test_a_card_the_foundation_buries_becomes_its_sibling():
    # 2026-12-04: 8d read as 8h in Kc..9c 8h 7c 6d; fine while hearts showed 8h (the
    # duplicate repair), unreadable once 9h went up.
    s = board(["Kc Qh Jc 10d 9c 8h 7c 6d", "Kd"], foundations="4s 9h 3c 2d")
    StateBuilder._repair_buried(s)
    StateBuilder._check_rules(s)
    assert s.repairs == [("column 1", "8h", "8d")] and s.is_valid


def test_a_buried_card_whose_sibling_is_also_seen_is_left_alone():
    s = board(["9c 8h", "8d"], foundations="9h")
    StateBuilder._repair_buried(s)
    assert s.repairs == []


def test_top_card_pinned_by_its_run_keeps_the_misread_suit():
    # 2026-12-04: shimmering Qc read as Kc; the real Kc tops column 1, Ks is in column 3
    s = board(["Kc Qd Jc", "Kc Jh 10s 9d", "Ks Qh"])
    StateBuilder._repair_run_top(s)
    StateBuilder._check_rules(s)
    assert s.repairs == [("column 2", "Kc", "Qc")] and s.is_valid


def test_top_card_left_alone_when_the_rules_leave_two_choices():
    s = board(["# Kd Jh 10s"])                 # Qc or Qs, and Kd is read only once
    StateBuilder._repair_run_top(s)
    assert s.repairs == []


def shiny(s, place, idx, value):
    from dataclasses import replace
    lst = s.tableau[place].faceup if isinstance(place, int) else s.waste
    lst[idx] = type(lst[idx])(lst[idx].card, replace(lst[idx].det, shimmer=value))


def test_a_shimmering_card_read_in_the_other_suit_is_the_bonus_suit():
    # 2026-12-04: diamonds shimmered; a shimmering 8d (under 7c) read as 8h, the real 8h plain
    s = board(["Js 10d 9s 8h 7s 6d", "Kd", "8h 7c", "Jd 10c 9d"])
    for col, i in [(0, 1), (0, 5), (1, 0), (2, 0), (3, 0), (3, 2)]:
        shiny(s, col, i, 0.3)
    StateBuilder._repair_bonus_suit(s, {"shimmer_min": 0.11, "bonus_min_cards": 3, "bonus_min_share": 0.6})
    assert s.repairs == [("column 3", "8h", "8d")]


def test_no_bonus_suit_without_enough_shimmering_cards():
    s = board(["8h 7c", "Kd"])
    shiny(s, 0, 0, 0.3); shiny(s, 1, 0, 0.3)
    StateBuilder._repair_bonus_suit(s, {"shimmer_min": 0.11, "bonus_min_cards": 3, "bonus_min_share": 0.6})
    assert s.repairs == []


def _column(labels: str, y0: float = 650, step: float = 78, skip: int | None = None):
    """Face-up cards with real strip positions; `skip`: index of a card the detector missed."""
    from solitaire.state import Card, PlacedCard
    from solitaire.vision.detection import Detection
    out = []
    for k, w in enumerate(labels.split()):
        if k != skip:
            out.append(PlacedCard(Card.parse(w), Detection(w, 0.9, 550, y0 + k * step, 700, y0 + k * step + 230)))
    return out


def test_a_card_the_detector_missed_is_put_back_in_its_gap():
    # 2026-12-04 live cash1: the shimmering 4c between 5d and 3h wasn't detected; 4s is up.
    s = board(["Kh Qc"], foundations="3d 4s Ac 2h")
    s.tableau[2].faceup = _column("9h 8c 7d 6c 5d 4c 3h", skip=5)
    StateBuilder._repair_gaps(s)
    StateBuilder._check_rules(s)
    col = s.tableau[2].faceup
    assert [str(p) for p in col] == ["9h", "8c", "7d", "6c", "5d", "4c", "3h"] and s.is_valid
    assert col[5].det.y1_px == 650 + 5 * 78 and s.repairs == [("column 3", "nothing", "4c")]


def test_no_card_put_back_without_a_gap_or_with_two_candidates():
    s = board(["Kh Qc"], foundations="3d 4s Ac 2h")
    s.tableau[2].faceup = _column("9h 8c 7d 6c 5d 3h")              # 3h right under 5d: a misread, not a gap
    StateBuilder._repair_gaps(s)
    two = board(["Kh Qc"], foundations="3d Ac 2h")                    # 4s not up: 4c or 4s
    two.tableau[2].faceup = _column("9h 8c 7d 6c 5d 4c 3h", skip=5)
    StateBuilder._repair_gaps(two)
    assert s.repairs == [] and two.repairs == []
