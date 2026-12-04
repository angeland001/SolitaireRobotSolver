"""Adds a row of the main menu's game list to auto-replay (README §3.6), from the live mirror.

Scroll the app's game list so the new row's Play button is fully on screen, then run
    python tools/add_game.py cash12 --cash
It grabs the screen (saved as Screenshots/Main Menu <name>.PNG), finds every row's green
button, and picks the one row whose entry-fee label isn't a known game. That label, at
play_dy above its button, becomes the game's template: a `menus.games` entry is added
to config/settings.yaml and assets/menus/game_<name>.png is cut. With several unknown
rows on screen it lists them; pass --row N (1 = top) to choose.
"""
import argparse
import re
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from solitaire.config import load_settings, repo_path  # noqa: E402

LABEL_W, LABEL_H = 166, 56     # same size as the existing label templates


def buttons(img, cfg) -> list[tuple[int, int]]:
    """Centres of the green Play/Free buttons fully inside the list, top to bottom."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (45, 120, 120), (80, 255, 255))
    x0, y0, x1, y1 = cfg["list_area"]
    lo, hi = cfg["play_y_range"]
    n, _, stats, cents = cv2.connectedComponentsWithStats(mask)
    out = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        cx, cy = cents[i]
        if area > 8000 and 200 < w < 400 and x >= x0 - 50 and x + w <= x1 + 50 and lo <= cy <= hi:
            out.append((int(round(cx)), int(round(cy))))
    return sorted(out, key=lambda c: c[1])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", help="short name, e.g. cash12 (letters, digits, _)")
    ap.add_argument("--cash", action="store_true", help="the entry fee is real money (asks before each session)")
    ap.add_argument("--row", type=int, help="which unknown row, 1 = top (when several are on screen)")
    args = ap.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9_]*", args.name):
        sys.exit("name: lowercase letters, digits and _, starting with a letter")

    settings = load_settings()
    cfg = settings["menus"]
    if args.name in cfg["games"]:
        sys.exit(f"{args.name} is already in menus.games")

    from solitaire.capture import ScreenNormalizer, open_source
    from solitaire.menus import MenuReader
    src = open_source(settings["capture"])
    try:
        img = ScreenNormalizer(settings["screen"], settings["capture"]).normalize(src.grab()).image
    finally:
        src.close()
    reader = MenuReader(settings)
    if reader.classify(img).name != "main_menu":
        sys.exit("the main menu isn't on screen")

    rows = []
    for bx, by in buttons(img, cfg):
        ly = by - cfg["play_dy"]
        box = [bx - LABEL_W // 2, ly - LABEL_H // 2, bx + LABEL_W - LABEL_W // 2, ly + LABEL_H - LABEL_H // 2]
        m = 30
        spot = [box[0] - m, box[1] - m, box[2] + m, box[3] + m]
        if box[1] < cfg["list_area"][1] or reader.white_span(img[box[1]:box[3], box[0]:box[2]]) is None:
            # 2026-12-04: a row whose label was behind the "Personal Max Win" banner got
            # the banner cut as its template
            rows.append((box, ["(label hidden: scroll it down)"]))
            continue
        # known = the reader's full test (score, beats the others, text width) finds it here;
        # a bare score isn't enough: "$1" scores >= 0.92 on "$12" (that's how $7 became cash12)
        known = [g for g in cfg["games"]
                 if (c := reader.game_label(img, g)) is not None
                 and abs(c[1] + cfg["games"][g].get("play_dy", cfg["play_dy"]) - by) < 40]
        rows.append((box, known))
    unknown = [r for r in rows if not r[1]]
    print(f"{len(rows)} rows on screen: " + ", ".join(k[0] if k else "NEW" for _, k in rows))
    if not unknown:
        sys.exit("no unknown row on screen: scroll so the new row's Play button is fully visible")
    if args.row is None and len(unknown) > 1:
        sys.exit(f"{len(unknown)} unknown rows on screen: pass --row 1..{len(unknown)} (top to bottom)")
    box = unknown[(args.row or 1) - 1][0]

    shot_name = f"Main Menu {args.name}.PNG"
    shots = repo_path(cfg["screenshots_dir"])
    cv2.imwrite(str(shots / shot_name), img)
    x0, y0, x1, y1 = box
    out = repo_path(cfg["templates_dir"]) / f"game_{args.name}.png"
    cv2.imwrite(str(out), img[y0:y1, x0:x1])

    path = repo_path("config/settings.yaml")
    raw = path.read_bytes()
    nl = "\r\n" if b"\r\n" in raw else "\n"
    text = raw.decode("utf-8")
    lines = text.split(nl)
    start = next(i for i, l in enumerate(lines) if l.strip() == "games:")
    end = start + 1
    while end < len(lines) and lines[end].startswith("    "):
        end += 1
    cash = ", cash: true" if args.cash else ""
    lines.insert(end, f'    {args.name}: {{from: "{shot_name}", box: {box}{cash}}}   # added by tools/add_game.py')
    path.write_bytes(nl.join(lines).encode("utf-8"))

    check = MenuReader(load_settings()).game_label(img, args.name)
    print(f"added {args.name}: label {box} from {shot_name} -> {out.name}"
          + ("" if check else "  WARNING: not found again on the same picture (another label looks alike?)"))
    print(f"look at {out} to check it is the entry fee; play it with --game {args.name}")


if __name__ == "__main__":
    main()
