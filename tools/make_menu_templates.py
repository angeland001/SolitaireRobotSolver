"""Cuts the menu templates (README §3.6) out of the owner's screenshots.

Every entry under settings `menus.screens` / `menus.parts` with `from` and `box` becomes
<menus.templates_dir>/<name>.png, and every `menus.games` entry game_<name>.png. Run again after changing a box or adding a screenshot;
--check then shows which screen each screenshot is recognised as.

Usage: python tools/make_menu_templates.py [--check]
"""
import argparse
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from solitaire.config import load_settings, repo_path  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="classify every screenshot with the new templates")
    args = ap.parse_args()
    cfg = load_settings()["menus"]
    shots, out = repo_path(cfg["screenshots_dir"]), repo_path(cfg["templates_dir"])
    out.mkdir(parents=True, exist_ok=True)
    entries = {**cfg["screens"], **cfg["parts"], **{f"game_{k}": v for k, v in cfg.get("games", {}).items()}}
    for name, entry in entries.items():
        if "from" not in entry:
            continue
        img = cv2.imread(str(shots / entry["from"]))
        if img is None:
            sys.exit(f"{name}: can't read {shots / entry['from']}")
        x0, y0, x1, y1 = entry["box"]
        cv2.imwrite(str(out / f"{name}.png"), img[y0:y1, x0:x1])
        print(f"  {name}: {x1 - x0}x{y1 - y0} px from {entry['from']}")
    if args.check:
        from solitaire.menus import MenuReader
        reader = MenuReader(load_settings())
        for f in sorted(shots.glob("*.PNG")):
            screen = reader.classify(cv2.imread(str(f)))
            scores = ", ".join(f"{k} {v:.2f}" for k, v in sorted(screen.scores.items(), key=lambda kv: -kv[1]))
            print(f"{f.name:40s} -> {screen.name:10s} ({scores})")


if __name__ == "__main__":
    main()
