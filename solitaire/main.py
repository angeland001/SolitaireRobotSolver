"""The game loop (README §3.5): read a stable board, choose a move, touch the screen,
check the board changed the way it should, repeat.

  python -m solitaire.main --dry-run   suggest moves over the live mirror; you play them by hand
  python -m solitaire.main             the plotter plays
  python -m solitaire.main --replay 3  plays 3 games in a row, tapping through the app's
                                       menus between them (start on any menu screen; README §3.6)
  ... --replay 3 --game gem1200        picks another row of the game list (settings menus.games)

Start it on a dealt board (menus and the pre-game screen are for a person).
Stop it any time with Ctrl+C; the pencil lifts and parks on the zero.

The loop stops when the board is won (or no face-down card is left: the app then
sorts the rest onto the foundations by itself; at the takeover position, stock and
waste empty too, it first waits game.takeover_wait_s for that), when the solver is stuck (it presses Finish
first if game.press_finish), when no stable board can be read game.max_unreadable
times in a row, or when a move leaves the board unchanged more than
game.max_missed_moves times (the tap didn't register: check pen-down, or re-zero).

When the mirror drops (black, frozen or no picture; solitaire/capture/watch.py) it
pauses instead of touching the screen, and stops if it isn't back within mirror.wait_s.
"""
import argparse
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from solitaire.config import load_settings, repo_path
from solitaire.executor import Action, Executor
from solitaire.solver import Move, Solver
from solitaire.solver.moves import FOUNDATION, TABLEAU, WASTE
from solitaire.state import Column, GameState, StableReader


def landed(move: Move, before: GameState, after: GameState) -> bool:
    """Did the move do what the solver expected? Stock taps only need the board to change."""
    if move.is_stock:
        return after.signature != before.signature
    card = move.card.card
    if move.dst == FOUNDATION:
        return any(p and p.card.suit == card.suit and p.card.rank >= card.rank for p in after.foundations)
    if move.dst == TABLEAU:
        return any(p.card == card for p in after.tableau[move.dst_index].faceup)
    return False


def facedown_left(state: GameState) -> int:
    return sum(len(col.facedown) for col in state.tableau)


def may_trigger_auto_finish(move: Move, state: GameState) -> bool:
    """After this move no tableau card is face down (it already was so, or the move turns
    the last one over). At some point after that the app sorts the rest onto the
    foundations by itself, but its exact condition is unknown: game 1 (2026-11-24) it did
    with the stock empty and 1 card on the waste; games 2 and 3 it didn't, with cards left
    in the stock, or the stock empty and 8 cards on the waste. So the loop never stops on
    a board it can read: it keeps playing, and a board that can't be read after such a
    move is taken as the app's finishing animation and win screen."""
    left = facedown_left(state)
    if left == 0:
        return True
    return (left == 1 and not move.is_stock and move.src == TABLEAU and move.src_depth == 0
            and bool(state.tableau[move.src_index].facedown))


def at_takeover(state: GameState, max_waste: int = 0) -> bool:
    """Stock empty, at most `max_waste` cards on the waste (counted, since the detector
    only sees the top one), no face-down tableau card: from here the app plays the rest
    by itself (README §6: seen with 1 waste card on 2026-11-24 and 2026-12-04)."""
    from solitaire.solver.memory import talon_size
    return state.stock is None and talon_size(state) <= max_waste and facedown_left(state) == 0


def foundation_count(state: GameState) -> int:
    return sum(p.card.rank for p in state.foundations if p)


AUTO_WON = "won (the app sorted the rest of the board by itself)"
MIRROR_LOST = "mirror dropped and didn't come back (mirror.wait_s)"


class GameLoop:
    """The loop itself, with every piece injected so it runs on fakes in tests.

    dry_run: never touches the screen; prints the suggestion and waits for you to play.
    """

    def __init__(self, reader: StableReader, solver: Solver, executor: Executor, settings: dict,
                 dry_run: bool = False, log: Callable[[str], None] = print,
                 aim_check: Callable[[Action], bool] | None = None,
                 on_stable: Callable[[GameState], None] | None = None,
                 on_unreadable: Callable[[], None] | None = None,
                 on_mismatch: Callable[[Move, GameState, GameState], None] | None = None,
                 mirror=None, on_pause: Callable[[str], None] | None = None,
                 menu_check: Callable[[], str | None] | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        """aim_check: called once, with the raised pencil over the first target; return
        False to stop (the zero is off). on_stable: sees every board the reader accepts.
        mirror: a MirrorWatch (`check()` -> problem or None); None = never pause.
        on_pause: called with the problem when the loop pauses for the mirror.
        menu_check: the app menu on screen, if any (solitaire/menus.py): when the board
        can't be read and a menu is up (the clock ran out, the rewards box), the game is over."""
        self.reader, self.solver, self.executor = reader, solver, executor
        self.cfg = settings["game"]
        self.dry_run = dry_run
        self.log = log
        self.aim_check = aim_check
        self.aimed = False            # the first-tap aim check has been done
        self.on_stable = on_stable or (lambda s: None)
        self.on_unreadable = on_unreadable or (lambda: None)
        self.on_mismatch = on_mismatch or (lambda m, b, a: None)
        self.sleep, self.clock = sleep, clock
        self.mirror = mirror
        self.mirror_cfg = settings.get("mirror", {})
        self.on_pause = on_pause or (lambda problem: None)
        self.menu_check = menu_check
        self.menu_seen: str | None = None
        self.moves_made = 0
        self.mismatches = 0
        self.pauses = 0
        self.takeover_checked = False   # waited at the takeover position once already
        self.takeover_waste: int = (settings.get("solver", {}).get("plan") or {}).get("takeover_waste", 0)

    def _read_change(self, before: GameState) -> tuple[GameState | None, bool]:
        after, changed = self.reader.read_change(before)
        if after is not None:
            self.on_stable(after)
        return after, changed

    def _log_timing(self, plotter_s: float) -> None:
        """Where a move's time goes (README §3.5): the plotter, then the wait for the screen
        to change (app animation + mirror delay), then for `agree_frames` reads to agree."""
        r = self.reader
        elapsed = getattr(r, "last_elapsed_s", None)
        if elapsed is None:
            return
        first = r.last_first_change_s
        changed = f"screen changed {first:.2f} s" if first is not None else "no change seen"
        self.log(f"   timing: plotter {plotter_s:.2f} s, {changed}, read done {elapsed:.2f} s "
                 f"({r.last_frames} frames)")

    def _read(self) -> GameState | None:
        tries = 0
        while tries < self.cfg["max_unreadable"]:
            state = self.reader.read()
            if state is not None:
                self.on_stable(state)
                return state
            if self.menu_check is not None:
                self.menu_seen = self.menu_check()
                if self.menu_seen:
                    self.log(f"   the {self.menu_seen} screen is up: the game is over")
                    return None
            mirror = self._wait_mirror()
            if mirror == "lost":
                return None
            if mirror == "resumed":
                continue        # the mirror was down: that read doesn't count
            tries += 1
            self.log(f"  no stable board yet: {'; '.join(self.reader.last_issues) or 'reads keep changing'}")
        self.on_unreadable()
        return None

    def _wait_mirror(self, ignore_frozen: bool = False) -> str:
        """'ok' if the mirror shows the live screen, else pause until it does: 'resumed',
        or 'lost' after mirror.wait_s. Nothing touches the screen while paused.
        ignore_frozen: a still picture is fine here (the win screen, whose timer has
        stopped, after the app took over: the loop ends without touching anything)."""
        if self.mirror is None:
            return "ok"
        problem = self.mirror.check()
        if problem is None:
            return "ok"
        if getattr(self.mirror, "kind", None) == "frozen":
            # A still picture is fine on the win screen, and on any app menu (they stand still).
            if ignore_frozen or (self.menu_check is not None and self.menu_check()):
                return "ok"
        self.pauses += 1
        wait = self.mirror_cfg.get("wait_s", 120)
        self.log(f"   PAUSED: {problem}. Not touching the screen; waiting up to {wait:.0f} s for the mirror")
        self.on_pause(problem)
        deadline = self.clock() + wait
        while self.clock() < deadline:
            self.sleep(self.mirror_cfg.get("poll_s", 0.5))
            if self.mirror.check() is None:
                self.log("   mirror is back; reading the board again before the next touch")
                return "resumed"
        self.log(f"   still no mirror after {wait:.0f} s: {self.mirror.problem}")
        return "lost"

    def _wait_takeover(self, state: GameState) -> tuple[str | None, GameState | None]:
        """At the takeover position: give the app game.takeover_wait_s to start finishing.
        Returns (AUTO_WON, None) if it did, else (None, the board to play on)."""
        wait = self.cfg["takeover_wait_s"]
        self.log(f"\n{state}\n   TAKEOVER position (stock empty, <= {self.takeover_waste} on the waste, nothing face down): "
                 f"waiting up to {wait:.1f} s for the app to finish the game")
        try:
            after, changed = self.reader.read_change(state, timeout_s=wait)
        except TypeError:       # a reader without a timeout argument (tests)
            after, changed = self.reader.read_change(state)
        if after is not None:
            self.on_stable(after)
        if after is None:
            if self._wait_mirror(ignore_frozen=True) != "ok":
                return None, self._read()
            self.log("   the board went unreadable: the app's finishing animation (takeover confirmed)")
            return AUTO_WON, None
        if changed and foundation_count(after) > foundation_count(state):
            self.log("   cards moved to the foundations by themselves: the app is finishing (takeover confirmed)")
            return AUTO_WON, None
        if not changed:
            self.log(f"   the app did NOT take over within {wait:.1f} s; playing on "
                     "(README §6: the auto-finish condition needs another look)")
        return None, after

    def run(self) -> str:
        """Plays until it stops; returns why it stopped."""
        state = self._read()
        missed = 0
        while True:
            if state is None:
                if self.menu_seen:
                    return f"game over (the {self.menu_seen} screen is up)"
                return "no stable board (mirror dropped, or a menu is on screen)"
            if state.is_won:
                return "won"
            if at_takeover(state, self.takeover_waste) and not self.takeover_checked and self.cfg.get("takeover_wait_s"):
                self.takeover_checked = True
                won, state = self._wait_takeover(state)
                if won:
                    return won
                continue

            move = self.solver.choose_move(state)
            if move is None and hasattr(self.solver, "release_blocked"):
                freed = self.solver.release_blocked()
                if freed:
                    # Finishing costs the game; another try at a move that failed once costs a tap.
                    names = ", ".join(f"{c} {src}->{dst} {i + 1}" for c, src, dst, i in freed)
                    self.log(f"   stuck with blocked moves; trying them once more: {names}")
                    move = self.solver.choose_move(state)
            if move is None:
                self.log(f"\n{state}\n   {getattr(self.solver, 'last_plan', '') or 'stuck'}")
                if self.cfg["press_finish"] and not self.dry_run:
                    mirror = self._wait_mirror()
                    if mirror == "lost":
                        return MIRROR_LOST
                    if mirror == "resumed":
                        state = self._read()
                        continue
                    action = self.executor.plan_button("finish")
                    self.log(f"stuck -> {action}")
                    self.executor.perform(action)
                return "stuck (Finish)" if self.cfg["press_finish"] else "stuck"

            nudges = self.cfg["retry_nudges"]
            action = self.executor.plan(move, state, nudge=0.0 if self.dry_run else nudges[min(missed, len(nudges) - 1)])
            self.log(f"\n{state}\n=> {action}")
            if getattr(self.solver, "last_plan", ""):
                self.log(f"   {self.solver.last_plan}")

            if self.dry_run:
                self.log("   (dry run: play it by hand)")
                after, changed = self._read_change(state)
                while not changed:
                    if after is None and may_trigger_auto_finish(move, state):
                        return AUTO_WON
                    if after is None and self.menu_check is not None:
                        # No board: the clock ran out, or the game ended some other way
                        # (2026-12-04: the rewards box sat there and this loop waited forever).
                        self.menu_seen = self.menu_check()
                        if self.menu_seen:
                            self.log(f"   the {self.menu_seen} screen is up: the game is over")
                            return f"game over (the {self.menu_seen} screen is up)"
                    after, changed = self._read_change(state)
                self.moves_made += 1
                # Whatever you played, the solver's stock memory follows the suggestion only if it matched.
                if landed(move, state, after):
                    self.solver.executed(move)
                state = after
                continue

            if self.aim_check is not None and not self.aimed:
                self.aimed = True
                self.executor.hover(action)
                if not self.aim_check(action):
                    return "stopped at the aim check"

            mirror = self._wait_mirror()
            if mirror == "lost":
                return MIRROR_LOST
            if mirror == "resumed":
                state = self._read()    # the board may have changed while the mirror was down
                continue

            t0 = time.monotonic()
            self.executor.perform(action)
            t1 = time.monotonic()
            after, changed = self._read_change(state)
            self._log_timing(t1 - t0)
            if not changed:
                # Unreadable or unchanged after a touch: if the mirror dropped, the picture
                # can't be trusted, so wait for it and look again before calling it a miss
                # (a retry on a frozen picture would play a second move blind). A still
                # picture after the last flip may be the app's win screen: no retry follows.
                mirror = self._wait_mirror(ignore_frozen=after is None and may_trigger_auto_finish(move, state))
                if mirror == "lost":
                    return MIRROR_LOST
                if mirror == "resumed":
                    after = self._read()
                    changed = after is not None and after.signature != state.signature
                    if after is None:
                        return "no stable board after the mirror came back"
            if after is None:
                if may_trigger_auto_finish(move, state):
                    self.moves_made += 1
                    return AUTO_WON
                state = self._read()
                continue
            if not changed:
                # One more look before touching the screen again: a tap the app took late
                # would otherwise be followed by a retry that plays a second, unplanned move
                # (2026-11-24: 8c and Js both moved, then the retry moved Qh / 10h too).
                late = self.reader.read()
                if late is not None and late.signature != state.signature:
                    self.on_stable(late)
                    self.log("   the tap registered late; not tapping again")
                    after, changed = late, True
            if not changed:
                missed += 1
                self.log(f"   board unchanged ({missed}/{self.cfg['max_missed_moves']})")
                if missed > self.cfg["max_missed_moves"]:
                    if self.aim_check is None:
                        return "moves stopped registering (check pen-down, re-zero the plotter)"
                    # Probably drift: re-aim on this card, then carry on.
                    target = self.executor.plan(move, state)
                    self.executor.hover(target)
                    if not self.aim_check(target):
                        return "moves stopped registering; stopped at the re-aim"
                    missed = 0
                state = after
                continue
            missed = 0
            self.moves_made += 1
            if move.src == WASTE or move.is_recycle:
                # The waste fan keeps sliding after the top card settles, and the app ignores
                # taps until it stops: 16 of 18 missed taps (2026-11-24) came right after one.
                self.sleep(self.cfg.get("settle_after_waste_s", 0.0))
            if landed(move, state, after):
                self.solver.executed(move)
            else:
                # The app's tap rule picked another place than predicted (README §3.3/§6).
                self.mismatches += 1
                self.log(f"   MISMATCH: {move} did not land as predicted; board now:\n{after}")
                self.on_mismatch(move, state, after)
                if hasattr(self.solver, "failed"):
                    where = f"{move.card} -> {move.dst} {move.dst_index + 1}"
                    if self.solver.failed(move, suspect=bool(state.repairs)):
                        self.log(f"   not trying {where} again this game")
                    else:
                        self.log(f"   {where} may be tried again (the board read clean; maybe the tap misfired)")
            state = after


def no_picture(problem: str) -> GameState:
    """An empty, invalid board for a frame the source couldn't give."""
    return GameState([None] * 4, [], None, [Column() for _ in range(7)], issues=[problem])


GAME_OVER = ("won", "stuck", "no stable board", "game over")   # reasons a menu may follow


def replay(nav, play_one: Callable[[], str], games: int, log: Callable[[str], None]) -> str:
    """Auto-replay (README §3.6): menus -> game, `games` times, then back to the main menu.
    nav: a MenuNavigator. play_one: plays one game, returns why it stopped. A game that
    stopped for any other reason than GAME_OVER (plotter, mirror, misses, Ctrl+C) ends the
    session there: those need a person."""
    for g in range(1, games + 1):
        result = nav.go("game", board_ok=g == 1)      # later boards are the last game's
        if result != "ok":
            return f"menus before game {g}: {result}"
        log(f"\n{'=' * 16} GAME {g}/{games} {'=' * 16}")
        reason = play_one()
        for _ in range(3):
            # Stopped on unreadable boards while the game is still on (2026-12-04): play on
            # with a fresh solver instead of going to the menus.
            if not reason.startswith("no stable board") or nav.look()[0].name != "board":
                break
            log("   the game board is still up: playing on")
            reason = play_one()
        if not reason.startswith(GAME_OVER):
            return f"game {g} stopped: {reason}"
    result = nav.go("main_menu", board_ok=False)
    return f"{games} games played" if result == "ok" else f"menus after game {games}: {result}"


def make_read_state(source, normalizer, detector, builder, recorder=None) -> Callable[[], GameState]:
    """source: a frame source, or a MirrorWatch around one (its grab returns None when
    there is no picture)."""
    def read_state() -> GameState:
        frame = source.grab()
        if frame is None:
            return no_picture(getattr(source, "problem", None) or "no picture")
        screen = normalizer.normalize(frame)
        h, w = screen.image.shape[:2]
        state = builder.build(detector.detect(screen.image), w, h)
        if not screen.aspect_ok:
            state.issues.append(f"mirror crop aspect {screen.aspect:.4f} is not the iPad's")
        if recorder is not None:
            recorder.add(state, screen.image)
        return state
    return read_state


def make_aim_check(plotter, axes, log: Callable[[str], None]) -> Callable[[Action], bool]:
    """The first tap of a session goes nowhere until you confirm the pencil is on target.
    If it isn't, you jog it onto the target and that spot becomes the target's mm
    position (a re-zero on the game board itself, no touch page needed)."""
    from solitaire.calibration.axes import DIRECTIONS
    from solitaire.plotter import GrblError

    def aim_check(action: Action) -> bool:
        target = action.points_mm[0]
        print(f"\nAIM CHECK: the raised pencil is over the middle of the card for: {action.label}")
        if input("Is the tip right over that card? [y = play / n = fix it] ").strip().lower().startswith("y"):
            return True
        print("Jog the tip over the card: up/down/left/right [mm] (screen directions), "
              "ok = it's on target now, quit = stop")
        while True:
            parts = input(f"[{plotter.pos_mm[0]:.1f}, {plotter.pos_mm[1]:.1f}] aim > ").split()
            if not parts:
                continue
            if parts[0] in ("quit", "q"):
                return False
            if parts[0] == "ok":
                dx, dy = target[0] - plotter.pos_mm[0], target[1] - plotter.pos_mm[1]
                plotter.set_position(*target)
                log(f"aim corrected by ({dx:+.1f}, {dy:+.1f}) mm: the pencil was that far from where "
                    "the plotter thought. Small and steady = the zero was off; growing during play = skipped steps.")
                return True
            if parts[0] in DIRECTIONS:
                try:
                    plotter.jog(*axes.screen_delta(parts[0], float(parts[1]) if len(parts) > 1 else 2))
                except (GrblError, ValueError) as e:
                    print(f"  {e}")
            else:
                print("  up/down/left/right [mm] | ok | quit")
    return aim_check


def beep(times: int = 1) -> None:
    try:
        import winsound
        for _ in range(times):
            winsound.MessageBeep(winsound.MB_ICONHAND)
            time.sleep(0.4)
    except (ImportError, RuntimeError):
        print("", end="", flush=True)


def notify_win(log: Callable[[str], None]) -> None:
    """A banner and a few beeps, so you hear it from across the room."""
    log("\n" + "=" * 40 + "\n   GAME WON\n" + "=" * 40)
    try:
        import winsound
        for _ in range(3):
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
            time.sleep(0.4)
    except (ImportError, RuntimeError):
        print("\a", end="", flush=True)


def main():
    settings = load_settings()
    pcfg, scr = settings["plotter"], settings["screen"]
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="suggest moves only; the plotter isn't used")
    ap.add_argument("--port", default=pcfg["port"], help="COMx, or auto (default from settings)")
    ap.add_argument("--no-aim-check", action="store_true",
                    help="skip hovering over the first target and asking before the first tap")
    ap.add_argument("--replay", type=int, nargs="?", const=settings["replay"]["max_games"], metavar="N",
                    help=f"play N games in a row through the app's menus (default {settings['replay']['max_games']})")
    games = settings["menus"]["games"]
    ap.add_argument("--game", default=settings["menus"]["game"], metavar="NAME[,NAME...]",
                    help=f"which game in the main menu's list --replay plays: {', '.join(games)} "
                         f"(default {settings['menus']['game']}); a,b = a if it's in the list, else b")
    args = ap.parse_args()
    unknown = [g for g in args.game.split(",") if g not in games]
    if unknown:
        ap.error(f"unknown game {', '.join(unknown)}: one of {', '.join(games)}")
    for g in args.game.split(","):
        missing = [n for n in games[g].get("needs", []) if n not in games]
        if missing:
            ap.error(f"{g} can't be told apart from {', '.join(missing)} until that row is added "
                     f"(tools/add_game.py {missing[0]} ...)")
    if args.replay and any(games[g].get("cash") for g in args.game.split(",")) and not args.dry_run:
        # Cash games cost real money per entry; naming one with --game is the owner's go-ahead.
        print(f"'{args.game}' has a cash entry fee: {args.replay} game(s) will spend real money.")

    # Heavy imports here, so `--help` and the tests don't load YOLO or open ports.
    from solitaire.calibration import Axes, Calibration
    from solitaire.capture import ScreenNormalizer, open_source
    from solitaire.capture.watch import MirrorWatch
    from solitaire.menus import MenuNavigator, MenuReader
    from solitaire.plotter import Grbl, GrblError, PortNotFound, find_port
    from solitaire.state import StateBuilder
    from solitaire.vision import CardDetector
    from solitaire.vision.misreads import MisreadRecorder, mismatch_confusion

    log_dir = repo_path(settings["game"]["log_dir"])
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{datetime.now():%Y%m%d_%H%M%S}{'_dry' if args.dry_run else ''}.log"
    log_file = open(log_path, "w", encoding="utf-8")

    def log(msg: str):
        print(msg)
        log_file.write(f"[{datetime.now():%H:%M:%S.%f}"[:-3] + f"] {msg}\n")
        log_file.flush()

    cal = Calibration.load()
    source = MirrorWatch(open_source(settings["capture"]), settings["mirror"], settings["capture"]["black_threshold"])
    normalizer = ScreenNormalizer(scr, settings["capture"])
    recorder = MisreadRecorder(repo_path(settings["game"]["misread_dir"]))
    reader = StableReader(make_read_state(source, normalizer, CardDetector(), StateBuilder(), recorder), settings)

    def on_stable(state: GameState):
        for true, read in recorder.settled(state):
            log(f"   misread: {true} read as {read} (frame saved for labelling)")

    def on_unreadable():
        recorder.save_unreadable()
        log("   last frame saved for labelling (unreadable board)")

    def on_mismatch(move: Move, before: GameState, after: GameState):
        pair = mismatch_confusion(move, before, after)
        if pair:
            recorder.save_mismatch(before, *pair)
            log(f"   misread on every frame: {pair[0]} read as {pair[1]} (frame saved for labelling)")
        else:
            recorder.save_mismatch_frames(before, after, f"MISMATCH: {move}")
            log("   frames before and after the move saved for labelling")

    plotter = None
    try:
        if not args.dry_run:
            try:
                port = find_port(args.port, pcfg.get("usb_ids"))
            except PortNotFound as e:
                sys.exit(str(e))
            bounds = cal.screen_bounds_mm(scr["width_px"], scr["height_px"], settings["game"]["bounds_margin_mm"])
            plotter = Grbl(port, pcfg["baud"], pcfg, bounds_mm=bounds)
            log(f"{plotter.banner} on {port}; safe area {tuple(round(b, 1) for b in bounds)} mm")

        executor = Executor(cal, plotter, settings)
        aim_check = None if args.no_aim_check or plotter is None else make_aim_check(plotter, Axes.load(), log)
        menus = MenuReader(settings) if args.replay else None

        def grab_screen():
            frame = source.grab()
            return None if frame is None else normalizer.normalize(frame).image

        def menu_check():
            img = grab_screen()
            name = menus.classify(img).name if img is not None else "unknown"
            # The board is a known screen but not a menu: an unsteady read on it (deal animation,
            # the bonus-wheel pop-up) is not the game ending (2026-12-04, cash1: stopped after 0 moves).
            return None if name in ("unknown", "board") else name

        nav = (MenuNavigator(menus, grab_screen, executor, settings, log=log, dry_run=args.dry_run,
                             mirror=source, aim_check=aim_check, game=args.game) if menus else None)

        def plotter_reason(e) -> str:
            reason = f"plotter error: {e}"
            if "Timeout" in str(e):
                # 2026-12-04: GRBL went silent mid-game and stayed silent (not even a banner
                # on reconnect) until the Arduino was power-cycled.
                reason += (". If it stays silent: unplug the Arduino's USB and 12 V for ~10 s, "
                           "check plotter_console.py, then calibrate.py --rezero (the zero is lost)")
            return reason

        def play_one() -> str:
            loop = GameLoop(reader, Solver(settings), executor, settings,     # a fresh solver per game
                            dry_run=args.dry_run, log=log, on_stable=on_stable,
                            on_unreadable=on_unreadable, on_mismatch=on_mismatch,
                            mirror=source, on_pause=lambda problem: beep(2),
                            menu_check=menu_check if menus else None, aim_check=aim_check)
            loop.aimed = nav is not None and nav.aim_check is None and aim_check is not None  # menus did it
            t0 = time.monotonic()
            try:
                reason = loop.run()
            except KeyboardInterrupt:
                reason = "stopped by you (Ctrl+C)"
            except GrblError as e:
                reason = plotter_reason(e)
            if reason.startswith("won") and settings["game"].get("notify_win", True):
                notify_win(log)
            log(f"\nStopped: {reason}. {loop.moves_made} moves in {time.monotonic() - t0:.0f} s, "
                f"{loop.mismatches} landed somewhere unexpected, {loop.pauses} pauses for the mirror, "
                f"{recorder.saved} misread frames saved. "
                f"Log: {log_path}")
            return reason

        if nav is None:
            play_one()
        else:
            try:
                result = replay(nav, play_one, args.replay, log)
            except KeyboardInterrupt:
                result = "stopped by you (Ctrl+C)"
            except GrblError as e:
                result = plotter_reason(e)
            log(f"\nReplay session: {result}. Log: {log_path}")
            beep(3)
    finally:
        if plotter is not None:
            try:
                # Opening the port resets GRBL and the zero becomes wherever the pencil is,
                # so always park on the zero before letting go.
                plotter.pen_up()
                plotter.move_to(0, 0)
            finally:
                plotter.close()
        source.close()
        log_file.close()


if __name__ == "__main__":
    main()
