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
    "loading": "Loading Screen.PNG",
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
    for name in ("ad", "ad2", "rewards", "end_match", "paused", "challenger", "main_menu"):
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
        "main_menu": [((1060, 1930, 1360, 2030), "challenger")],      # Play on the 20-gem row
        "challenger": [((600, 2150, 1040, 2270), "board")],           # Select
    }

    def __init__(self, start, loading_frames=2):
        self.screen, self.pending, self.loading = start, [], loading_frames
        self.taps = []

    def grab(self):
        if self.pending:
            return _shot("loading") if self.pending.pop(0) == "loading" else self._img(self.screen)
        return self._img(self.screen)

    def _img(self, name):
        return BOARD if name == "board" else _shot(name)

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

    def perform(self, action):
        self.app.tap(*action)

    def hover(self, action):
        pass


def nav_for(app, reader, settings=SETTINGS):
    t = [0.0]
    settings = {**settings, "menus": {**settings["menus"], "settle_s": 0.0, "change_timeout_s": 1.0,
                                       "unknown_timeout_s": 5}}
    return MenuNavigator(reader, app.grab, FakeExecutor(app), settings, log=lambda m: None,
                         sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])


def test_from_the_rewards_box_to_a_new_game(reader):
    app = FakeApp("rewards")
    assert nav_for(app, reader).go("game") == "ok"
    assert app.screen == "board"
    assert app.taps == ["Claim", "Play (20-gem game)", "Pick a Suit panel", "Select"]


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
    assert app.taps == []


def test_missing_20_gem_row_never_taps_play(reader):
    menu = shot("main_menu").copy()
    menu[1830:1915, 1130:1320] = 120                    # the "20" entry fee isn't there
    app = FakeApp("main_menu")
    app._img = lambda name: menu if name == "main_menu" else BOARD
    result = nav_for(app, reader).go("game")
    assert "20-gem row" in result and app.taps == []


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
