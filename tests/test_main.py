"""GameLoop with a scripted screen and a recording executor (no YOLO, no plotter)."""
import numpy as np
from boards import board

from solitaire.calibration import Calibration
from solitaire.config import load_settings
from solitaire.executor import Executor
from solitaire.main import GameLoop, landed
from solitaire.solver import Solver
from solitaire.state import Card, PlacedCard
from solitaire.vision.detection import Detection

SETTINGS = load_settings()
CAL = Calibration(np.diag([0.1, 0.1, 1.0]), 0.0, 0, "test")

START = board(["## Ah", "## 9s"])                       # Ah should go up
AFTER_ACE = board(["# 5c", "## 9s"], foundations="Ah")  # the flip revealed 5c
WON = board([], foundations="Kc Kd Kh Ks", stock=False)
STUCK = board(["## 9s", "## 4d"], waste="2c", stock=False)


class ScriptedReader:
    """read()/read_change() hand out the next board from a list; None = nothing stable."""

    def __init__(self, boards):
        self.boards = list(boards)
        self.last_issues = ["scripted"]

    def _next(self):
        return self.boards.pop(0) if self.boards else None

    def read(self):
        return self._next()

    def read_change(self, before):
        after = self._next()
        return after, after is not None and after.signature != before.signature


class RecordingExecutor(Executor):
    def __init__(self):
        super().__init__(CAL, None, SETTINGS)
        self.done = []

    def perform(self, action):
        self.done.append(action.label)

    def hover(self, action):
        self.done.append("hover " + action.label)


def loop(boards, dry_run=False, settings=SETTINGS, aim_check=None):
    ex = RecordingExecutor()
    gl = GameLoop(ScriptedReader(boards), Solver(settings), ex, settings, dry_run=dry_run,
                  log=lambda m: None, aim_check=aim_check, sleep=lambda s: None)
    return gl, ex


def test_failed_aim_check_never_taps():
    gl, ex = loop([START, AFTER_ACE, WON], aim_check=lambda action: False)
    assert gl.run() == "stopped at the aim check"
    assert len(ex.done) == 1 and ex.done[0].startswith("hover tap Ah")


def test_aim_check_is_asked_once():
    asked = []
    gl, ex = loop([START, AFTER_ACE, WON], aim_check=lambda a: asked.append(a) or True)
    assert gl.run() == "won" and len(asked) == 1
    assert [d.split()[0] for d in ex.done] == ["hover", "tap", "draw"]


def test_plays_until_won():
    gl, ex = loop([START, AFTER_ACE, WON])
    # after the ace, 5c has nothing to do, so the solver draws; the next board is the win
    assert gl.run() == "won"
    assert ex.done[0].startswith("tap Ah") and ex.done[1] == "draw from stock"
    assert gl.moves_made == 2 and gl.mismatches == 0


def test_stuck_presses_finish_only_when_enabled():
    for press, reason, done in ((True, "stuck (Finish)", ["press Finish"]), (False, "stuck", [])):
        settings = {**SETTINGS, "solver": {**SETTINGS["solver"], "max_recycles": 0},
                    "game": {**SETTINGS["game"], "press_finish": press}}
        gl, ex = loop([STUCK], settings=settings)
        assert gl.run() == reason and ex.done == done


def test_missed_taps_stop_the_loop():
    gl, ex = loop([START] * 10)
    assert "stopped registering" in gl.run()
    assert len(ex.done) == SETTINGS["game"]["max_missed_moves"] + 1


def test_retries_are_nudged_along_the_card():
    s = board(["## Ah", "## 9s"])
    s.tableau[0].faceup = [PlacedCard(Card.parse("Ah"), Detection("Ah", 1.0, 250, 800, 350, 880))]
    ex = RecordingExecutor()
    ys = []
    ex.perform = lambda action: ys.append(action.points_px[0][1])
    gl = GameLoop(ScriptedReader([s] * 10), Solver(SETTINGS), ex, SETTINGS, log=lambda m: None)
    gl.run()
    assert ys == [840 + n * 80 for n in SETTINGS["game"]["retry_nudges"]]   # middle, lower, higher


def test_repeated_misses_re_aim_and_continue():
    asked = []
    gl, ex = loop([START] * 8 + [AFTER_ACE, WON],     # each miss also re-reads once
                  aim_check=lambda a: asked.append(a.label) or True)
    assert gl.run() == "won"
    assert len(asked) == 2      # first-tap check, then the re-aim after 3 misses


def test_a_tap_that_registers_late_is_not_retried():
    # The change came after change_timeout_s: the extra read sees it, so no second tap.
    gl, ex = loop([START, START, AFTER_ACE, WON])
    assert gl.run() == "won"
    assert [d.startswith("tap Ah") for d in ex.done].count(True) == 1


def test_mismatch_is_counted_not_fatal():
    elsewhere = board(["## 9s", "## Ah"])  # board changed, but Ah isn't on a foundation
    gl, _ = loop([START, elsewhere, WON])
    assert gl.run() == "won" and gl.mismatches == 1


def test_no_board_stops():
    gl, ex = loop([])
    assert gl.run().startswith("no stable board") and ex.done == []


def test_dry_run_never_touches():
    gl, ex = loop([START, AFTER_ACE, WON], dry_run=True)
    assert gl.run() == "won" and ex.done == []


def test_landed():
    from solitaire.solver import legal_moves
    move = next(m for m in legal_moves(START) if str(m.card) == "Ah")
    assert landed(move, START, AFTER_ACE)
    assert not landed(move, START, START)


# Once no tableau card is face down the app sorts the rest by itself at some point (exact
# condition unknown), so the loop keeps playing and a blank screen after such a move is the win.
LAST_FLIP = board(["# 5c", "Kd"], foundations="4c 4d")             # 5c up turns the last card over
ALL_UP_STOCK_LEFT = board(["Qs", "Kd"], foundations="5c 4d")
ALL_UP_WASTE_LEFT = board(["Qs", "Kd"], foundations="5c 4d", waste="7s 10s 4h", stock=False)


def test_last_flip_then_blank_screen_is_a_win():
    gl, ex = loop([LAST_FLIP, None])
    assert gl.run().startswith("won") and len(ex.done) == 1


def test_all_face_up_keeps_playing_until_the_app_takes_over():
    # Games 2 and 3, 2026-11-24: it stopped on boards like these, but the app hadn't finished.
    gl, ex = loop([ALL_UP_STOCK_LEFT, ALL_UP_WASTE_LEFT, None])
    assert gl.run().startswith("won") and len(ex.done) == 2


def test_stock_empty_waste_left_keeps_playing():
    gl, ex = loop([ALL_UP_WASTE_LEFT, None])
    assert gl.run().startswith("won") and len(ex.done) == 1


def test_blank_screen_mid_game_is_not_a_win():
    gl, ex = loop([START, None])
    assert not gl.run().startswith("won")


def test_dry_run_last_flip_is_a_win():
    gl, ex = loop([LAST_FLIP, None], dry_run=True)
    assert gl.run().startswith("won")


def test_a_move_that_mismatched_twice_is_not_tried_again():
    # 2026-11-24: an undetected waste top made "Qd W->c5" fail every pass.
    elsewhere = board(["## 9s", "## Ah"])          # the tap changed the board, Ah didn't go up
    gl, ex = loop([START, elsewhere, START, elsewhere, START, WON])   # ... and the same board comes back
    assert gl.run() == "won" and gl.mismatches >= 2
    assert ("Ah", "tableau", "foundation", 0) in gl.solver.blocked
    assert [d.startswith("tap Ah") for d in ex.done].count(True) == 2
    assert not ex.done[-1].startswith("tap Ah")


def test_a_clean_read_mismatch_is_tried_again():
    # 2026-11-24: a tap on waste 10h (read right) did a recycle; blocking 10h->c3 at once
    # left nothing to play and the game ended stuck.
    elsewhere = board(["## 9s", "## 8h"])          # the tap did something else (no Ah to play here)
    gl, ex = loop([START, elsewhere, START, AFTER_ACE, WON])
    gl.run()
    assert [d.startswith("tap Ah") for d in ex.done].count(True) == 2
    assert ("Ah", "tableau", "foundation", 0) not in gl.solver.blocked


def test_a_mismatch_on_a_repaired_board_blocks_at_once():
    start = board(["## Ah", "## 9s"])
    start.repairs.append(("column 1", "Ad", "Ah"))
    elsewhere = board(["## 9s", "## Ah"])
    gl, ex = loop([start, elsewhere, START, WON])
    gl.run()
    assert ("Ah", "tableau", "foundation", 0) in gl.solver.blocked
    assert [d.startswith("tap Ah") for d in ex.done].count(True) == 1


def test_stuck_releases_blocked_moves_once():
    solver = Solver(SETTINGS)
    move = solver.choose_move(START)
    assert move is not None and str(move.card) == "Ah"
    solver.failed(move, suspect=True)
    assert solver.is_blocked(move)
    assert solver.release_blocked() == [("Ah", "tableau", "foundation", 0)]
    assert not solver.is_blocked(move)
    assert solver.failed(move) is True          # failed again after its extra try: blocked for good
    assert solver.release_blocked() == []


# Takeover position (README §3.4 "fastest finish"): stock and waste empty, nothing face
# down. The loop waits game.takeover_wait_s for the app to finish before playing on.
TAKEOVER = board(["Kd", "Qd"], foundations="Kc Jd Kh Ks", stock=False)
TAKEOVER_SORTING = board(["Kd"], foundations="Kc Qd Kh Ks", stock=False)


def test_takeover_then_blank_screen_is_a_win_without_a_touch():
    gl, ex = loop([TAKEOVER, None])
    assert gl.run() == "won (the app sorted the rest of the board by itself)" and ex.done == []


def test_takeover_with_cards_moving_up_by_themselves_is_a_win():
    gl, ex = loop([TAKEOVER, TAKEOVER_SORTING])
    assert gl.run().startswith("won") and ex.done == []


def test_takeover_that_does_not_come_plays_on():
    gl, ex = loop([TAKEOVER, TAKEOVER, TAKEOVER_SORTING, WON])
    assert gl.run() == "won"
    assert ex.done and ex.done[0].startswith("tap Qd")     # waited once, then played it itself


class FakeMirror:
    """check() hands out the next verdict (None = live); live once the list runs out."""

    def __init__(self, verdicts):
        self.verdicts = list(verdicts)
        self.problem = None

    def check(self):
        self.problem = self.verdicts.pop(0) if self.verdicts else None
        self.kind = self.problem
        return self.problem


def mirror_loop(boards, verdicts, wait_s=1.0):
    t = [0.0]
    settings = {**SETTINGS, "mirror": {**SETTINGS["mirror"], "wait_s": wait_s, "poll_s": 0.5}}
    ex = RecordingExecutor()
    gl = GameLoop(ScriptedReader(boards), Solver(settings), ex, settings, log=lambda m: None,
                  mirror=FakeMirror(verdicts), sleep=lambda s: t.__setitem__(0, t[0] + s),
                  clock=lambda: t[0])
    return gl, ex


def test_frozen_mirror_pauses_then_rereads_before_touching():
    # frozen before the first tap, back on the next look: the board is read again, then tapped
    gl, ex = mirror_loop([START, START, AFTER_ACE, WON], ["frozen", None])
    assert gl.run() == "won" and gl.pauses == 1
    assert ex.done[0].startswith("tap Ah")


def test_mirror_that_never_comes_back_stops_without_touching():
    gl, ex = mirror_loop([START, AFTER_ACE, WON], ["black"] * 10, wait_s=1.0)
    assert gl.run() == "mirror dropped and didn't come back (mirror.wait_s)" and ex.done == []


def test_unchanged_board_on_a_frozen_mirror_is_not_retried():
    # The tap registered, but the picture froze: after the mirror returns the board has
    # changed, so there is no second (blind) tap.
    gl, ex = mirror_loop([START, START, AFTER_ACE, WON], [None, "frozen", None])
    assert gl.run() == "won"
    assert [d.startswith("tap Ah") for d in ex.done].count(True) == 1


def test_unreadable_reads_while_the_mirror_is_down_do_not_count():
    reads = [None] * (SETTINGS["game"]["max_unreadable"] + 2) + [START, AFTER_ACE, WON]
    verdicts = ["black", None] * (SETTINGS["game"]["max_unreadable"] + 2)
    gl, ex = mirror_loop(reads, verdicts)
    assert gl.run() == "won"


def test_a_still_win_screen_after_the_last_flip_is_a_win_not_a_frozen_mirror():
    gl, ex = mirror_loop([LAST_FLIP, None], [None] + ["frozen"] * 10)
    assert gl.run().startswith("won") and gl.pauses == 0


def test_a_black_picture_after_the_last_flip_is_not_called_a_win():
    gl, ex = mirror_loop([LAST_FLIP, None], [None] + ["black"] * 10)
    assert not gl.run().startswith("won")


def test_takeover_with_one_card_left_on_the_waste():
    # The game of 2026-12-04 10:27: the app took over right after Qh W->c5, 1 card on the waste.
    one_left = board(["Kd", "Qd"], foundations="Kc Jd Kh Qs", waste="Ks", stock=False)
    gl, ex = loop([one_left, None])
    assert gl.run().startswith("won") and ex.done == []


def test_dry_run_ends_when_a_menu_replaces_the_board():
    # 2026-12-04: the clock ran out during a dry run; the rewards box came up and the
    # loop waited for the suggested move forever.
    ex = RecordingExecutor()
    gl = GameLoop(ScriptedReader([START] + [None] * 3), Solver(SETTINGS), ex, SETTINGS, dry_run=True,
                  log=lambda m: None, sleep=lambda s: None, menu_check=lambda: "rewards")
    assert gl.run() == "game over (the rewards screen is up)" and ex.done == []


def test_live_game_ends_when_a_menu_replaces_the_board():
    ex = RecordingExecutor()
    gl = GameLoop(ScriptedReader([START] + [None] * 6), Solver(SETTINGS), ex, SETTINGS,
                  log=lambda m: None, sleep=lambda s: None, menu_check=lambda: "rewards")
    assert gl.run() == "game over (the rewards screen is up)"
