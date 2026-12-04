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
  challenger  tap the "Pick a Suit" panel (panels come in random order), then Select
  main_menu   check the 20-gem row is where it always is, then tap its Play
  unknown     loading screens and animations: wait (menus.unknown_timeout_s at most)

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
        for name in list(self.cfg["screens"]) + list(self.cfg["parts"]):
            img = cv2.imread(str(tdir / f"{name}.png"))
            if img is None:
                raise FileNotFoundError(f"menu template {name}.png missing in {tdir}: "
                                        "run tools/make_menu_templates.py")
            self.templates[name] = img
        self.threshold = self.cfg["match_threshold"]

    def find(self, img: np.ndarray, name: str) -> tuple[float, tuple[int, int]]:
        """Best score of template `name` and the top-left where it was found (full-size
        px). Searched around its own box (search_margin_px), or in the part's `search`
        box, at menus.match_scale (half size: ~4x faster, still sharp enough for titles)."""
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
                 clock: Callable[[], float] = time.monotonic):
        self.reader, self.grab, self.executor = reader, grab, executor
        self.cfg = settings["menus"]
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
        action = self.executor.plan_point(x, y, label)
        if self.dry_run:
            self.log(f"   menu: {action}  (dry run: tap it yourself)")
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

    def _tap_until_left(self, screen: str, x: float, y: float, label: str) -> str:
        """Tap until `screen` is no longer showing. Returns 'ok', or why it gave up.
        Retry k taps at the screen's nudges[k] (px offsets inside the button), if it has any."""
        tries = self.cfg["tap_tries"]
        nudges = self.cfg["screens"].get(screen, {}).get("nudges") or [[0, 0]]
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
    def go(self, target: str) -> str:
        """Drive to `target` ('game' or 'main_menu'). Returns 'ok', or why it stopped."""
        unknown_since = None
        last = None
        while True:
            screen, img = self.look()
            if screen.name != last:
                self.log(f"   menu screen: {screen.name}")
                last = screen.name
            if screen.name == "unknown":
                unknown_since = unknown_since if unknown_since is not None else self.clock()
                if self.clock() - unknown_since > self.cfg["unknown_timeout_s"]:
                    return f"no menu screen recognised for {self.cfg['unknown_timeout_s']} s"
                self.sleep(0.5)
                continue
            unknown_since = None
            if screen.name == target:
                return "ok"
            self.sleep(self.cfg["settle_s"])          # let the pop-up finish arriving
            result = self._handle(screen.name)
            if result == "game_started":
                if target == "game":
                    return "ok"
                return "a game started while heading for the main menu"
            if result != "ok":
                return result

    def _handle(self, name: str) -> str:
        screens = self.cfg["screens"]
        if name in ("ad", "rewards", "end_match", "paused"):
            labels = {"ad": "close the ad (red X)", "rewards": "Claim", "end_match": "End Now", "paused": "Resume"}
            return self._tap_until_left(name, *screens[name]["tap"], labels[name])
        if name == "main_menu":
            _, img = self.look()
            if img is None or self.reader.found(img, "gem20_row") is None:
                return "main menu, but the 20-gem row isn't where it always is: not tapping Play"
            return self._tap_until_left("main_menu", *self.cfg["parts"]["gem20_row"]["tap"], "Play (20-gem game)")
        if name == "challenger":
            return self._challenger()
        return f"don't know what to do on the {name} screen"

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
