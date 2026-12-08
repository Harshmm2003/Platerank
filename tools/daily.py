"""Build one of the three daily emails (7:30am / 1:30pm / 6:30pm) and save it - FREE, no AI calls.

    python tools/daily.py cafe_athena --slot morning        # writes data/live/cafe_athena/digests/<date>-morning.html + .txt
    python tools/daily.py cafe_athena --schedule            # prints the Windows Task Scheduler commands (doesn't run them)

Nothing is emailed: sending needs the app online (so the Approve links open) and an email account.
Each run adds a dated "job" line to the action log, which the next email reports under "What PlateRank did".
"""
import argparse, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from platerank import automation, pipeline

TIMES = {"morning": "07:30", "midday": "13:30", "evening": "18:30"}


def schedule_commands(slug: str) -> list[str]:
    py, here = sys.executable, ROOT
    cmds = [f'schtasks /Create /TN "PlateRank {slot} {slug}" /SC DAILY /ST {t} '
            f'/TR "\\"{py}\\" \\"{here / "tools" / "daily.py"}\\" {slug} --slot {slot}"'
            for slot, t in TIMES.items()]
    cmds.append(f'schtasks /Create /TN "PlateRank weekly re-check {slug}" /SC WEEKLY /D MON /ST 06:00 '
                f'/TR "\\"{py}\\" \\"{here / "tools" / "recheck.py"}\\" {slug} --yes"   (COSTS MONEY each week)')
    return cmds


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build a daily PlateRank email (free; not sent).")
    ap.add_argument("slug")
    ap.add_argument("--slot", choices=list(TIMES), default="morning")
    ap.add_argument("--schedule", action="store_true", help="print Task Scheduler commands and stop")
    args = ap.parse_args(argv)
    if pipeline.get_profile(args.slug) is None or args.slug == pipeline.EXAMPLE_SLUG:
        print(f"'{args.slug}' isn't a saved restaurant.")
        return 2
    if args.schedule:
        print("Copy these into PowerShell to schedule PlateRank on this laptop (it must be on at those times):\n")
        print("\n\n".join(schedule_commands(args.slug)))
        return 0
    d = automation.digest(args.slug, args.slot)
    folder = pipeline.state_dir(args.slug) / "digests"
    folder.mkdir(parents=True, exist_ok=True)
    stem = folder / f"{time.strftime('%Y-%m-%d')}-{args.slot}"
    stem.with_suffix(".html").write_text(f"<!doctype html><meta charset=utf-8><title>{d['subject']}</title>{d['html']}", encoding="utf-8")
    stem.with_suffix(".txt").write_text(f"Subject: {d['subject']}\n\n{d['text']}", encoding="utf-8")
    automation.log_action(args.slug, "digest", f"{d['clock']} email built ({len(d['approve_links'])} to approve) - not sent",
                          by="PlateRank")
    print(f"{d['subject']}\nSaved {stem.with_suffix('.html')} (not sent).")
    return 0


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    sys.exit(main())
