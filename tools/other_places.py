"""The weekly list of places students wrote under "Not on the list?" (T33).

    DATABASE_URL=postgresql://... python tools/other_places.py --days 7

Prints each place with how many times it was asked for and the listed stop
most often picked as nearest, most asked first. A place that keeps coming
up is a candidate for a new stop: add it to `PLACES`, `PARENT` and `COORDS`
in `app/places.py` (with its road leg) through a reviewed PR. Read-only, and
no email is stored with these rows, so none is printed.
"""
import argparse
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from app.store import Store          # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--top", type=int, default=20)
    args = ap.parse_args()
    url = os.environ.get("DATABASE_URL") or "sqlite://rides.db"
    rows = Store(url).other_places_report(args.days, args.top)
    if not rows:
        print(f"Nothing written under 'Not on the list?' in {args.days} days.")
        return
    width = max(len(r["place"]) for r in rows)
    print(f"{'Place'.ljust(width)}  Times  Nearest stop picked")
    for r in rows:
        print(f"{r['place'].ljust(width)}  {r['times']:>5}  {r['nearest_stop']}")


if __name__ == "__main__":
    main()
