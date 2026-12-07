"""Auto-replay (README §3.6): recognise the app's menu screens and tap through them.

MenuReader finds each screen by template matching on the normalised screen (native
1640x2360 px, the same size as the owner's screenshots the templates were cut from;
tools/make_menu_templates.py). Matching is colour TM_CCOEFF_NORMED, which ignores a
uniform dimming, so a pop-up over a darkened board still matches. Each template is also
tried at menus.scales: the mirror crop can be a percent or two off, which misaligns the
ends of a wide template (the 961 px challenger title fell to 0.59 at 2%).

MenuNavigator drives from whatever screen is showing to a target:

  ad          tap the red X (only the X: ads carry purchase buttons)
  rewards     "Challenge Rewards" (after a win, a loss, or the clock): tap Claim
  end_match   "End Match?" (after the loop pressed Finish): tap End Now
  paused      "Game Paused" (bumped by mistake): tap Resume
  match       "Challenger Match" pop-up (prize pool, entry fee) after a list Play: its Play
              (its X when heading for the main menu). Before main_menu: the menu shows through.
  total_win, congrats, season_rank
              tap-to-continue overlays after a game (settings: tap, label)
  wheel       the prize-pool wheel: wait, never tap (moves on by itself)
  challenger  tap the "Pick a Suit" panel (panels come in random order), then Select
  main_menu   find the chosen game's row by its entry-fee label (menus.games; --game),
              scrolling the list if it isn't on screen, then tap that row's Play
  board       a game in progress (the Pause button): heading for a game, that's it; heading for
              the main menu, report it. Never tapped. After a game ended (board_ok=False) or
              once go() has tapped, a board is waited out instead (board_wait_s at most).
  unknown     loading screens and transition animations: wait; after unknown_tap_after_s, tap
              a neutral spot (unknown_tap) every unknown_tap_every_s, since some transitions
              move on when tapped (menus.unknown_timeout_s at most). Not when the last known
              screen was the main menu (pop-ups there come and go; the spot is the SALE icon):
              a pop-up while scrolling the list is waited out and the search starts over.

go("game") returns once a game has started (the challenger screen was left after
Select); go("main_menu") stops at the main menu (after the last game's Claim).
Every tap is checked: if the screen doesn't change within change_timeout_s, it taps
again, up to tap_tries, then gives up. A black or missing mirror pauses it (a still
picture doesn't: menus legitimately stand still).
"""
import time
from dataclasses import dataclass, field
from typing import Callable

import cv2
import numpy as np

from solitaire.config import repo_path


@dataclass
class Screen:
    name: str                                   # a menus.screens key, or "unknown"
    scores: dict = field(default_factory=dict)  # best score per screen template
    loc: tuple[int, int] | None = None          # top-left where the winning template was found


class MenuReader:
    def __init__(self, settings: dict):
        self.cfg = settings["menus"]
        tdir = repo_path(self.cfg["templates_dir"])
        self.templates = {}
        names = list(self.cfg["screens"]) + list(self.cfg["parts"])
        names += [f"game_{g}" for g in self.cfg.get("games", {})]
        for name in names:
            img = cv2.imread(str(tdir / f"{name}.png"))
            if img is None:
                raise FileNotFoundError(f"menu template {name}.png missing in {tdir}: "
                                        "run tools/make_menu_templates.py")
            self.templates[name] = img
        self.threshold = self.cfg["match_threshold"]
        # where each game label's white amount text sits inside its template (see game_label)
        self.text_span = {n: self.white_span(t) for n, t in self.templates.items() if n.startswith("game_")}

    @staticmethod
    def white_span(img: np.ndarray) -> tuple[int, int] | None:
        """First and last column with near-white text (>= 3 px tall) in img, or None."""
        cols = np.flatnonzero(((img.min(axis=2) > 200).sum(axis=0)) >= 3)
        return (int(cols[0]), int(cols[-1])) if len(cols) else None

    def find(self, img: np.ndarray, name: str, search: list | None = None) -> tuple[float, tuple[int, int]]:
        """Best score of template `name` and the top-left where it was found (full-size
        px). Searched around its own box (search_margin_px), or in the part's `search`
        box, at menus.match_scale (half size: ~4x faster, still sharp enough for titles)."""
        if search is not None:
            entry = {"search": search}
        elif name.startswith("game_"):
            entry = {"search": self.cfg["list_area"]}    # rows scroll: look in the whole list
        else:
            entry = {**self.cfg["screens"], **self.cfg["parts"]}[name]
        tpl = self.templates[name]
        th, tw = tpl.shape[:2]
        H, W = img.shape[:2]
        if "search" in entry:
            x0, y0, x1, y1 = entry["search"]
        else:
            m = self.cfg["search_margin_px"]
            bx0, by0, bx1, by1 = entry["box"]
            x0, y0, x1, y1 = bx0 - m, by0 - m, bx1 + m, by1 + m
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
        k = self.cfg.get("match_scale", 1.0)
        region = img[y0:y1, x0:x1]
        if k != 1.0:
            region = cv2.resize(region, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        best = (0.0, (x0, y0))
        for scale in self.cfg.get("scales", [1.0]):
            t = cv2.resize(tpl, None, fx=scale * k, fy=scale * k, interpolation=cv2.INTER_AREA)                 if scale * k != 1.0 else tpl
            if region.shape[0] < t.shape[0] or region.shape[1] < t.shape[1]:
                continue
            res = cv2.matchTemplate(region, t, cv2.TM_CCOEFF_NORMED)
            _, score, _, (lx, ly) = cv2.minMaxLoc(res)
            # back to full-size px, as the top-left of the 1.0-scale template (taps add its half size)
            fx = lx / k - (tw - tw * scale) / 2
            fy = ly / k - (th - th * scale) / 2
            if score > best[0]:
                best = (float(score), (int(round(x0 + fx)), int(round(y0 + fy))))
        return best

    def game_label(self, img: np.ndarray, game: str) -> tuple[float, float] | None:
        """Centre (full-size px) of `game`'s entry-fee label in the list, or None.

        Labels look alike ("$1" scores 0.88 on "$20"), so the match must clear
        menus.game_threshold, beat every other game's template on the same spot, and the
        white amount text across the whole entry-fee column (menus.label_column) must end
        where it does in the template (menus.text_span_tolerance_px): "$12" holds "$1" plus a
        digit sticking out to the right, "$33" holds "$3"."""
        score, loc = self.find(img, f"game_{game}")
        if score < self.cfg["game_threshold"] or not self._text_fits(img, game, loc):
            return None
        th, tw = self.templates[f"game_{game}"].shape[:2]
        m = 30
        spot = [loc[0] - m, loc[1] - m, loc[0] + tw + m, loc[1] + th + m]
        own = self.find(img, f"game_{game}", spot)[0]      # same search as the rivals get
        for other in self.cfg["games"]:
            if other == game:
                continue
            o_score, o_loc = self.find(img, f"game_{other}", spot)
            # a rival counts only if its text fits here too ("$1" scores 0.975 on "$12")
            if o_score >= own and self._text_fits(img, other, o_loc):
                return None
        return loc[0] + tw / 2, loc[1] + th / 2

    def _text_fits(self, img: np.ndarray, game: str, loc: tuple[int, int]) -> bool:
        """The white amount text across the entry-fee column ends where it does in the
        template found at loc. Right edge only: the icon's highlights are white too (live)."""
        want = self.text_span[f"game_{game}"]
        if want is None:
            return True
        th = self.templates[f"game_{game}"].shape[0]
        cx0, cx1 = self.cfg["label_column"]
        got = self.white_span(img[max(0, loc[1]):loc[1] + th, cx0:cx1])
        return got is not None and abs(cx0 + got[1] - (loc[0] + want[1])) <= self.cfg["text_span_tolerance_px"]

    def found(self, img: np.ndarray, name: str) -> tuple[int, int] | None:
        score, loc = self.find(img, name)
        return loc if score >= self.threshold else None

    def classify(self, img: np.ndarray) -> Screen:
        """The first screen (in menus.screens order) whose template is found."""
        scores, winner = {}, None
        for name in self.cfg["screens"]:
            score, loc = self.find(img, name)
            scores[name] = score
            if winner is None and score >= self.threshold:
                winner = (name, loc)
        if winner is None:
            return Screen("unknown", scores)
        return Screen(winner[0], scores, winner[1])


class MenuNavigator:
    """grab: the normalised screen image (BGR), or None when there's no picture.
    executor: plan_point()/perform()/hover(). mirror: a MirrorWatch or None.
    aim_check: asked once before the first touch, like the game loop's (None = skip)."""

    def __init__(self, reader: MenuReader, grab: Callable[[], np.ndarray | None], executor, settings: dict,
                 log: Callable[[str], None] = print, dry_run: bool = False, mirror=None,
                 aim_check=None, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic, game: str | list[str] | None = None):
        self.reader, self.grab, self.executor = reader, grab, executor
        self.cfg = settings["menus"]
        game = game or self.cfg["game"]
        self.games = game.split(",") if isinstance(game, str) else list(game)   # in order of preference
        for g in self.games:
            if g not in self.cfg["games"]:
                raise ValueError(f"unknown game {g!r}: one of {', '.join(self.cfg['games'])}")
        self.game = self.games[0]
        self.mirror_cfg = settings.get("mirror", {})
        self.log, self.dry_run, self.mirror = log, dry_run, mirror
        self.aim_check = aim_check
        self.sleep, self.clock = sleep, clock
        self.taps = 0

    # ---- looking ---------------------------------------------------------------
    def look(self) -> tuple[Screen, np.ndarray | None]:
        img = self.grab()
        if img is None:
            return Screen("unknown"), None
        return self.reader.classify(img), img

    # ---- touching --------------------------------------------------------------
    def _mirror_ok(self) -> bool:
        """Wait out a black or missing picture (not a still one) before touching."""
        if self.mirror is None:
            return True
        deadline = self.clock() + self.mirror_cfg.get("wait_s", 120)
        warned = False
        while self.mirror.check() is not None and getattr(self.mirror, "kind", None) != "frozen":
            if not warned:
                self.log(f"   PAUSED (menus): {self.mirror.problem}")
                warned = True
            if self.clock() >= deadline:
                return False
            self.sleep(self.mirror_cfg.get("poll_s", 0.5))
        return True

    def _tap(self, x: float, y: float, label: str) -> bool:
        """One tap; False if the mirror is gone or the aim check says stop."""
        return self._do(self.executor.plan_point(x, y, label), "tap it yourself")

    def _do(self, action, by_hand: str) -> bool:
        if self.dry_run:
            self.log(f"   menu: {action}  (dry run: {by_hand})")
            return True
        if not self._mirror_ok():
            self.log("   menu: no mirror; not tapping")
            return False
        if self.aim_check is not None:
            check, self.aim_check = self.aim_check, None
            self.executor.hover(action)
            if not check(action):
                return False
        self.log(f"   menu: {action}")
        self.executor.perform(action)
        self.taps += 1
        return True

    def _tap_until_left(self, screen: str, x: float, y: float, label: str, nudge: bool = True) -> str:
        """Tap until `screen` is no longer showing. Returns 'ok', or why it gave up.
        Retry k taps at the screen's nudges[k] (px offsets inside the button), if it has any."""
        tries = self.cfg["tap_tries"]
        nudges = (self.cfg["screens"].get(screen, {}).get("nudges") if nudge else None) or [[0, 0]]
        for k in range(tries):
            dx, dy = nudges[min(k, len(nudges) - 1)]
            if not self._tap(x + dx, y + dy, label if not (dx or dy) else f"{label}, nudged ({dx:+d}, {dy:+d}) px"):
                return "stopped (no mirror, or at the aim check)"
            deadline = self.clock() + (60.0 if self.dry_run else self.cfg["change_timeout_s"])
            while self.clock() < deadline:
                now, _ = self.look()
                if now.name != screen:
                    return "ok"
                self.sleep(0.3)
            self.log(f"   menu: still on {screen} after '{label}'")
        return f"'{label}' did nothing {tries} times on the {screen} screen"

    # ---- driving ---------------------------------------------------------------
    def go(self, target: str, board_ok: bool = True) -> str:
        """Drive to `target` ('game' or 'main_menu'). Returns 'ok', or why it stopped.
        board_ok=False: the board on screen is the game that just ended (2026-12-04, cash1:
        the won board stayed up and was taken for the next game), so wait up to
        board_wait_s for it to give way instead of accepting or reporting it. A board seen
        after this call has tapped is never the game either (cash1: one flashed up between
        Play and the challenger screen); only the challenger's Select starts one."""
        unknown_since = board_since = None
        last = known = waiting = None
        wait_since = 0.0
        interruptions = 0
        taps0 = self.taps
        self.target = target
        while True:
            screen, img = self.look()
            if screen.name != last:
                self.log(f"   menu screen: {screen.name}")
                last = screen.name
            if screen.name == "unknown":
                if unknown_since is None:
                    unknown_since = self.clock()
                    next_tap = unknown_since + self.cfg.get("unknown_tap_after_s", float("inf"))
                if self.clock() - unknown_since > self.cfg["unknown_timeout_s"]:
                    return f"no menu screen recognised for {self.cfg['unknown_timeout_s']} s"
                # Never over the main menu: there (820, 300) is the SALE shop icon, and its
                # pop-ups come and go by themselves (2026-12-04, cash1 replay).
                if (img is not None and self.clock() >= next_tap and "unknown_tap" in self.cfg
                        and known != "main_menu"):
                    # a transition screen: a tap on a neutral spot sometimes moves it on
                    if not self._tap(*self.cfg["unknown_tap"], "tap a neutral spot (transition screen?)"):
                        return "stopped (no mirror, or at the aim check)"
                    next_tap = self.clock() + self.cfg["unknown_tap_every_s"]
                self.sleep(0.5)
                continue
            unknown_since = None
            known = screen.name
            if self.cfg["screens"].get(screen.name, {}).get("wait"):
                # an overlay that moves on by itself (the prize-pool wheel): never tap it
                if screen.name != waiting:
                    waiting, wait_since = screen.name, self.clock()
                if self.clock() - wait_since > self.cfg["unknown_timeout_s"]:
                    return f"the {screen.name} screen stayed up for {self.cfg['unknown_timeout_s']} s"
                self.sleep(0.5)
                continue
            waiting = None
            if screen.name == "board":
                if board_ok and self.taps == taps0:
                    return "ok" if target == "game" else "a game board is up"
                if board_since is None:
                    board_since = self.clock()
                if self.clock() - board_since > self.cfg["board_wait_s"]:
                    return f"a game board stayed up for {self.cfg['board_wait_s']:.0f} s"
                self.sleep(0.5)
                continue
            board_since = None
            if screen.name == target:
                return "ok"
            self.sleep(self.cfg["settle_s"])          # let the pop-up finish arriving
            result = self._handle(screen.name)
            if result == "game_started":
                if target == "game":
                    return "ok"
                return "a game started while heading for the main menu"
            if result == "interrupted":
                interruptions += 1
                if interruptions > self.cfg.get("max_interruptions", 10):
                    return f"the main menu was interrupted {interruptions - 1} times"
                self.log("   menu: something came up over the main menu: waiting, then searching again")
                continue
            if result != "ok":
                return result

    def _handle(self, name: str) -> str:
        screens = self.cfg["screens"]
        if name in ("ad", "rewards", "end_match", "paused"):
            labels = {"ad": "close the ad (red X)", "rewards": "Claim", "end_match": "End Now", "paused": "Resume"}
            return self._tap_until_left(name, *screens[name]["tap"], labels[name])
        entry = screens.get(name, {})
        if "label" in entry and "tap" in entry:       # tap-to-continue overlays (total_win, congrats, ...)
            return self._tap_until_left(name, *entry["tap"], entry["label"])
        if name == "main_menu":
            return self._play_game()
        if name == "match":
            if getattr(self, "target", "game") == "game":
                return self._tap_until_left("match", *screens["match"]["tap"], "Play (Challenger Match pop-up)")
            return self._tap_until_left("match", *screens["match"]["close"], "close the Challenger Match pop-up (X)",
                                        nudge=False)          # the nudges are for its big Play button
        if name == "challenger":
            return self._challenger()
        return f"don't know what to do on the {name} screen"

    # ---- the game list ---------------------------------------------------------
    def _play_y(self, img) -> float | None:
        """y of the chosen game's Play button on this image, or None if its row isn't shown."""
        c = self.reader.game_label(img, self.game)
        return None if c is None else c[1] + self.cfg["games"][self.game].get("play_dy", self.cfg["play_dy"])

    def _scroll(self, dy: float, img) -> np.ndarray | None:
        """Drag the list so its content moves up by dy px (negative: down). Returns the
        settled image, or None when the list didn't move (its end, or no picture)."""
        x0, y0 = self.cfg["scroll_from"]
        if dy < 0:                                   # start low enough to drag downwards
            y0 = self.cfg["scroll_to"][1]
        action = self.executor.plan_drag(x0, y0, x0, y0 - dy, f"scroll the game list ({'down' if dy > 0 else 'up'})")
        if not self._do(action, "scroll it yourself"):
            return None
        deadline = self.clock() + (60.0 if self.dry_run else 0.0)
        while True:
            self.sleep(self.cfg["scroll_settle_s"])
            _, now = self.look()
            if now is None:
                return None
            if self._list_moved(img, now) or self.clock() >= deadline:
                break
        return now if self._list_moved(img, now) else None

    def _list_moved(self, a, b) -> bool:
        x0, y0, x1, y1 = self.cfg["list_area"]
        return float(np.mean(cv2.absdiff(a[y0:y1, x0:x1], b[y0:y1, x0:x1]))) > 4.0

    def _play_game(self) -> str:
        """The first of the chosen games (--game a,b) that's in the list: tap its Play."""
        for g in self.games:
            self.game = g
            result = self._play_one_game()
            if not result.endswith("(scrolled both ways)"):
                return result
            if g != self.games[-1]:
                self.log(f"   menu: no {g} game in the list; trying {self.games[self.games.index(g) + 1]}")
        return result

    def _play_one_game(self) -> str:
        """Find the chosen game's row (scrolling: down first, then up), tap its Play."""
        name = f"Play ({self.game})"
        lo, hi = self.cfg["play_y_range"]
        _, img = self.look()
        for direction in (+1, -1):
            for _ in range(self.cfg["max_scrolls"] + 1):
                if img is None:
                    return "main menu, but no picture"
                y = self._play_y(img)
                if y is not None and lo <= y <= hi:
                    return self._tap_until_left("main_menu", self.cfg["play_x"], y, name)
                if y is not None:                     # row half hidden: bring it to the middle
                    moved = self._scroll(y - (lo + hi) / 2, img)
                else:
                    step = self.cfg["scroll_from"][1] - self.cfg["scroll_to"][1]
                    moved = self._scroll(direction * step, img)
                if moved is None:
                    if y is not None:
                        return f"the {self.game} row is on screen but its Play couldn't be brought into reach"
                    break                             # end of the list this way: turn round
                img = moved
                if self.reader.classify(img).name != "main_menu":
                    return "interrupted"            # a pop-up over the menu: go() waits it out
        return f"the {self.game} game isn't in the main menu's list (scrolled both ways)"

    def _challenger(self) -> str:
        _, img = self.look()
        part = self.cfg["parts"]["pick_suit"]
        loc = self.reader.found(img, "pick_suit") if img is not None else None
        if loc is not None:
            th, tw = self.reader.templates["pick_suit"].shape[:2]
            x = loc[0] + tw / 2 + part["tap_offset"][0]
            y = loc[1] + th / 2 + part["tap_offset"][1]
            label = "Pick a Suit panel"
        else:
            x, y = self.cfg["fallback_panel"]
            label = "top panel (Pick a Suit not found)"
        if not self._tap(x, y, label):
            return "stopped (no mirror, or at the aim check)"
        self.sleep(self.cfg["settle_s"])
        result = self._tap_until_left("challenger", *self.cfg["select_button"], "Select")
        return "game_started" if result == "ok" else result
