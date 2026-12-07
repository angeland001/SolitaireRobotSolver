"""Auto-replay menus (README §3.6) on the owner's screenshots. Run: python -m pytest tests

The screenshots stay outside git (Screenshots/), so these tests skip without them.
"""
from functools import lru_cache

import cv2
import numpy as np
import pytest

from solitaire.config import load_settings, repo_path
from solitaire.main import replay
from solitaire.menus import MenuNavigator, MenuReader

SETTINGS = load_settings()
SHOTS = repo_path(SETTINGS["menus"]["screenshots_dir"])
pytestmark = pytest.mark.skipif(not SHOTS.exists(), reason="no Screenshots/ folder")

FILES = {
    "ad": "Ad example One.PNG", "ad2": "Ad example two.PNG", "rewards": "Game screen after ending match.PNG",
    "end_match": "Game asking to finish screen.PNG", "paused": "Game paused screen.PNG",
    "challenger": "Challenger bonus select.PNG", "main_menu": "Main Menu Screen with Game list.PNG",
    "loading": "Loading Screen.PNG", "board": "Game board.PNG", "match": "Challenger Match popup.PNG", "menu_top": "Main Menu top of list.PNG", "menu_cash3": "Main Menu cash3.PNG", "menu_cash12": "Main Menu cash12.PNG",
    "menu_cash7": "Main Menu cash7.PNG",
    "total_win": "IMG_0839.PNG", "congrats": "IMG_0840.PNG", "season_rank": "IMG_0841.PNG", "wheel": "IMG_0842.PNG",
    "match2": "IMG_0843.PNG",
}


@lru_cache(maxsize=None)
def _shot(name):
    return cv2.imread(str(SHOTS / FILES[name]))


def shot(name):
    return _shot(name).copy()


BOARD = np.full((2360, 1640, 3), (60, 90, 20), np.uint8)    # stands in for a game board (no menu)


@pytest.fixture(scope="module")
def reader():
    return MenuReader(SETTINGS)


def test_every_screenshot_is_recognised(reader):
    for name in ("ad", "ad2", "rewards", "end_match", "paused", "challenger", "match", "board", "main_menu",
                 "total_win", "congrats", "season_rank", "wheel", "match2"):
        assert reader.classify(shot(name)).name == name.rstrip("2")
    assert reader.classify(shot("loading")).name == "unknown"
    assert reader.classify(BOARD).name == "unknown"


def test_recognised_with_a_slightly_off_crop(reader):
    for name in ("challenger", "rewards", "main_menu"):
        img = cv2.warpAffine(shot(name), cv2.getRotationMatrix2D((820, 1180), 0, 1.025), (1640, 2360))
        assert reader.classify(img).name == name


class FakeApp:
    """The app as a screen graph: a tap inside a button's box moves to the next screen,
    via `loading` frames. Taps anywhere else change nothing."""

    BUTTONS = {   # screen: [(x0, y0, x1, y1), next]
        "ad": [((1280, 50, 1375, 145), "main_menu")],
        "rewards": [((580, 1440, 1060, 1570), "main_menu")],          # Claim
        "end_match": [((330, 1380, 790, 1510), "rewards")],           # End Now
        "main_menu": [((1060, 1930, 1360, 2030), "match")],           # Play on the 20-gem row (list scrolled down)
        "match": [((588, 1646, 1052, 1792), "challenger"),            # the pop-up's Play
                  ((1240, 525, 1330, 615), "main_menu")],             # its X
        "challenger": [((600, 2150, 1040, 2270), "board")],           # Select
    }

    def __init__(self, start, loading_frames=2):
        self.screen, self.pending, self.loading = start, [], loading_frames
        self.taps = []

    def grab(self):
        if self.pending:            # frames shown before `screen`: "loading", or any screen's name
            return self._img(self.pending.pop(0))
        return self._img(self.screen)

    def _img(self, name):
        return BOARD if name == "board" else _shot(name)

    def drag(self, y0, y1):
        """The game list: menu_top (top of the list) <-> main_menu (scrolled to the bottom)."""
        self.taps.append("drag up" if y1 < y0 else "drag down")
        if self.screen == "menu_top" and y1 < y0:
            self.screen = "main_menu"
        elif self.screen == "main_menu" and y1 > y0:
            self.screen = "menu_top"

    def tap(self, x, y, label):
        self.taps.append(label)
        for (x0, y0, x1, y1), nxt in self.BUTTONS.get(self.screen, []):
            if x0 <= x <= x1 and y0 <= y <= y1:
                self.screen = nxt
                self.pending = ["loading"] * self.loading


class FakeExecutor:
    def __init__(self, app):
        self.app = app

    def plan_point(self, x, y, label):
        return (x, y, label)

    def plan_drag(self, x0, y0, x1, y1, label):
        return ("drag", y0, y1)

    def perform(self, action):
        if action[0] == "drag":
            self.app.drag(*action[1:])
        else:
            self.app.tap(*action)

    def hover(self, action):
        pass


def nav_for(app, reader, settings=SETTINGS):
    t = [0.0]
    settings = {**settings, "menus": {**settings["menus"], "settle_s": 0.0, "change_timeout_s": 1.0,
                                       "unknown_timeout_s": 5, "unknown_tap_after_s": 2.0,
                                       "unknown_tap_every_s": 2.0}}
    return MenuNavigator(reader, app.grab, FakeExecutor(app), settings, log=lambda m: None,
                         sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])


def test_from_the_rewards_box_to_a_new_game(reader):
    app = FakeApp("rewards")
    assert nav_for(app, reader).go("game") == "ok"
    assert app.screen == "board"
    assert app.taps == ["Claim", "Play (gem20)", "Play (Challenger Match pop-up)", "Pick a Suit panel", "Select"]


def test_an_ad_is_closed_with_its_x_only(reader):
    app = FakeApp("ad")
    assert nav_for(app, reader).go("main_menu") == "ok"
    assert app.taps == ["close the ad (red X)"]


def test_a_stuck_game_ends_through_end_now_and_claim(reader):
    app = FakeApp("end_match")
    assert nav_for(app, reader).go("main_menu") == "ok"
    assert app.taps == ["End Now", "Claim"]


def test_a_tap_that_does_nothing_gives_up(reader):
    app = FakeApp("rewards")
    app.BUTTONS = {}                                    # Claim never works
    result = nav_for(app, reader).go("game")
    assert "did nothing" in result and app.taps == ["Claim"] * SETTINGS["menus"]["tap_tries"]


def test_an_unknown_screen_for_too_long_stops(reader):
    app = FakeApp("board")
    assert nav_for(app, reader).go("game").startswith("no menu screen recognised")
    assert set(app.taps) == {"tap a neutral spot (transition screen?)"}    # tried tapping it on


def test_a_transition_screen_that_needs_a_tap(reader):
    app = FakeApp("loading")
    app._img = lambda name: _shot(name) if name != "board" else BOARD
    app.BUTTONS = {**FakeApp.BUTTONS, "loading": [((0, 0, 1640, 2360), "main_menu")]}   # any tap moves it on
    assert nav_for(app, reader).go("main_menu") == "ok"
    assert app.taps == ["tap a neutral spot (transition screen?)"]


def test_each_game_label_is_found_only_on_its_own_row(reader):
    rows = {"main_menu": {"gem20": 1874, "gem1200": 1495, "cash1": 1116},
            "menu_top": {"cash20": 1878, "cash33": 1496, "free": 1225},
            "menu_cash3": {"cash3": 1118, "cash1": 1496, "gem1200": 1877},     # live captures
            "menu_cash12": {"cash12": 1251, "cash7": 1629, "cash3": 2007},
            "menu_cash7": {"cash7": 1341, "cash3": 1719}}
    for name, found in rows.items():
        for game in SETTINGS["menus"]["games"]:
            c = reader.game_label(shot(name), game)
            assert (None if c is None else round(c[1])) == (pytest.approx(found[game], abs=3) if game in found else None)


def test_scrolls_down_the_list_to_the_chosen_game(reader):
    app = FakeApp("menu_top")                           # the list starts at the top: no 20-gem row
    assert nav_for(app, reader).go("game") == "ok"
    assert app.taps == ["drag up", "Play (gem20)", "Play (Challenger Match pop-up)", "Pick a Suit panel", "Select"]


def test_scrolls_back_up_for_a_game_higher_in_the_list(reader):
    app = FakeApp("main_menu")
    settings = {**SETTINGS, "menus": {**SETTINGS["menus"], "game": "cash33"}}
    nav = nav_for(app, reader, settings)
    taps = []
    nav._tap_until_left = lambda screen, x, y, label: taps.append((label, round(y))) or "game_started"
    nav._play_game()
    assert app.taps[0] == "drag up" and "drag down" in app.taps          # bottom reached, turned round
    assert taps == [("Play (cash33)", pytest.approx(1602, abs=4))]


def test_missing_game_never_taps_play(reader):
    menu = shot("main_menu").copy()
    menu[1830:1915, 1130:1320] = 120                    # the "20" entry fee isn't there
    app = FakeApp("main_menu")
    app._img = lambda name: menu if name == "main_menu" else _shot(name) if name != "board" else BOARD
    result = nav_for(app, reader).go("game")
    assert "isn't in the main menu's list" in result
    assert not [t for t in app.taps if t.startswith("Play")]


def test_replay_plays_n_games_and_ends_on_the_main_menu(reader):
    app = FakeApp("main_menu")
    nav = nav_for(app, reader)
    games = []

    def play_one():
        games.append(app.screen)
        app.screen = "rewards"          # the game ends on the rewards box
        return "won"

    assert replay(nav, play_one, 3, lambda m: None) == "3 games played"
    assert games == ["board"] * 3 and app.screen == "main_menu"
    assert app.taps.count("Select") == 3 and app.taps.count("Claim") == 3


def test_replay_stops_on_a_game_that_needs_a_person(reader):
    app = FakeApp("main_menu")
    result = replay(nav_for(app, reader), lambda: "plotter error: timeout", 3, lambda m: None)
    assert result.startswith("game 1 stopped: plotter error")


def test_ad_retries_are_nudged_inside_the_x(reader):
    app = FakeApp("ad")
    app.BUTTONS = {}
    hits = []
    ex = FakeExecutor(app)
    ex.perform = lambda action: hits.append(action[:2])
    t = [0.0]
    settings = {**SETTINGS, "menus": {**SETTINGS["menus"], "settle_s": 0.0, "change_timeout_s": 1.0}}
    nav = MenuNavigator(reader, app.grab, ex, settings, log=lambda m: None,
                        sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
    nav.go("main_menu")
    x, y = SETTINGS["menus"]["screens"]["ad"]["tap"]
    assert hits == [(x + dx, y + dy) for dx, dy in SETTINGS["menus"]["screens"]["ad"]["nudges"]]


def test_free_first_else_the_20_gem_game(reader):
    app = FakeApp("main_menu")
    top = shot("menu_top")
    top[1160:1290, 1070:1360] = (90, 60, 230)            # no Free button today: the top row's button gone
    app._img = lambda name: top if name == "menu_top" else BOARD if name == "board" else _shot(name)
    settings = {**SETTINGS, "menus": {**SETTINGS["menus"], "game": "free,gem20"}}
    nav = nav_for(app, reader, settings)
    taps = []
    nav._tap_until_left = lambda screen, x, y, label: taps.append(label) or "game_started"
    nav._play_game()
    assert taps == ["Play (gem20)"]                      # Free searched both ways, then gem20
    assert "drag down" in app.taps


def test_free_is_tapped_on_its_button(reader):
    app = FakeApp("menu_top")
    settings = {**SETTINGS, "menus": {**SETTINGS["menus"], "game": "free,gem20"}}
    nav = nav_for(app, reader, settings)
    taps = []
    nav._tap_until_left = lambda screen, x, y, label: taps.append((label, round(y))) or "game_started"
    nav._play_game()
    assert taps == [("Play (free)", pytest.approx(1223, abs=6))] and app.taps == []


def test_add_game_finds_every_rows_button():
    import importlib.util
    spec = importlib.util.spec_from_file_location("add_game", repo_path("tools/add_game.py"))
    add_game = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(add_game)
    ys = lambda name: [y for _, y in add_game.buttons(shot(name), SETTINGS["menus"])]
    assert ys("main_menu") == [pytest.approx(y, abs=6) for y in (1222, 1601, 1980)]
    assert ys("menu_top") == [pytest.approx(y, abs=6) for y in (1223, 1604, 1981)]


def test_a_wider_amount_is_not_taken_for_a_shorter_one(reader):
    # "$12" contains "$1": the template matches, but the extra digit sticks out of it.
    menu = shot("main_menu")
    assert reader.game_label(menu, "cash1") is not None
    menu[1095:1138, 1278:1310] = 255                    # a digit after "$1" -> "$1?"
    assert reader.game_label(menu, "cash1") is None


def test_match_popup_is_closed_when_heading_for_the_main_menu(reader):
    app = FakeApp("match")
    assert nav_for(app, reader).go("main_menu") == "ok"
    assert app.taps == ["close the Challenger Match pop-up (X)"]


def test_a_game_board_is_never_tapped(reader):
    app = FakeApp("board")
    app._img = lambda name: _shot(name)
    assert nav_for(app, reader).go("main_menu") == "a game board is up" and app.taps == []
    assert nav_for(app, reader).go("game") == "ok" and app.taps == []


def test_replay_plays_on_when_the_board_is_still_up(reader):
    app = FakeApp("main_menu")
    app._img = lambda name: _shot(name)
    reasons = iter(["no stable board", "won"])
    games = []

    def play_one():
        games.append(1)
        r = next(reasons)
        app.screen, app.pending = ("board" if r.startswith("no stable") else "rewards"), []
        return r

    assert replay(nav_for(app, reader), play_one, 1, lambda m: None) == "1 games played"
    assert len(games) == 2


def test_the_won_board_is_waited_out_not_played_again(reader):
    # Live cash1 2026-12-04: the won board stayed up and was taken for game 3.
    app = FakeApp("main_menu")
    app._img = lambda name: _shot(name)
    games = []

    def play_one():
        games.append(app.screen)
        app.screen, app.pending = "rewards", ["board"] * 8     # the finished board lingers
        return "won"

    assert replay(nav_for(app, reader), play_one, 2, lambda m: None) == "2 games played"
    assert games == ["board", "board"] and app.taps.count("Select") == 2 and app.screen == "main_menu"


def test_a_board_flashing_up_before_the_challenger_screen_is_not_the_game(reader):
    # Live cash1 2026-12-04: a board showed between the match Play and the challenger screen.
    app = FakeApp("match")
    app._img = lambda name: _shot(name)
    tap = app.tap

    def tap_then_flash(x, y, label):
        tap(x, y, label)
        if app.screen == "challenger" and label.startswith("Play"):
            app.pending = ["board"] * 3
    app.tap = tap_then_flash
    assert nav_for(app, reader).go("game") == "ok"
    assert app.screen == "board" and app.taps[-1] == "Select"


def test_a_board_that_never_leaves_is_reported(reader):
    app = FakeApp("board")
    app._img = lambda name: _shot(name)
    result = nav_for(app, reader).go("game", board_ok=False)
    assert result.startswith("a game board stayed up") and app.taps == []


def test_a_pop_up_while_scrolling_is_waited_out_without_taps(reader):
    # Live cash1 replay 2026-12-04: a pop-up came over the menu after the first drag and the
    # session stopped. Now it's waited out (no neutral tap: on the menu that's the SALE icon).
    app = FakeApp("menu_top")                           # no 20-gem row: it must scroll
    drag = app.drag

    def drag_then_pop_up(y0, y1):
        drag(y0, y1)
        app.pending = ["loading"] * 7                   # stands in for the pop-up (unknown screen)
    app.drag = drag_then_pop_up
    assert nav_for(app, reader).go("game") == "ok"
    assert not [t for t in app.taps if "neutral" in t]
    assert app.taps.count("Select") == 1


def test_after_game_overlays_are_tapped_or_waited_out(reader):
    # Owner's screenshots 2026-12-04: TOTAL WIN -> Congrats -> wheel (waits) -> main menu.
    app = FakeApp("total_win")
    app._img = lambda name: _shot(name)
    app.BUTTONS = {**FakeApp.BUTTONS,
                   "total_win": [((700, 1400, 940, 1580), "congrats")],
                   "congrats": [((600, 1860, 1040, 1970), "wheel")],
                   "season_rank": [((0, 0, 1640, 2360), "main_menu")]}
    real_grab = app.grab
    seen = []

    def grab():
        seen.append(app.screen)
        if app.screen == "wheel" and seen.count("wheel") > 4:
            app.screen = "season_rank"             # the wheel moves on by itself
        return real_grab()
    app.grab = grab
    nav = nav_for(app, reader)
    nav.grab = grab
    assert nav.go("main_menu") == "ok"
    assert app.taps == ["Tap to Claim ($ banner)", "Tap to Collect", "Tap anywhere to skip"]
