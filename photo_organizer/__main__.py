"""Command line, mainly for development. The desktop app will use the same functions."""

import argparse
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from . import organize, plan, report, scan
from .library import Library, UserError
from .settings import LAYOUTS


def show_progress(done, total, message):
    if sys.stderr.isatty():
        print(f"\r{message}: {done}/{total}   ", end="\n" if done == total else "", file=sys.stderr, flush=True)


def cmd_scan(library, args):
    for folder in args.folders:
        library.add_source(folder)
    scan.scan(library, show_progress)
    for row in library.db.execute("SELECT kind, count(*) n FROM files WHERE present GROUP BY kind"):
        print(f"{row['n']:6} {row['kind']}")
    for row in library.db.execute("SELECT reason, count(*) n FROM notices GROUP BY reason"):
        print(f"{row['n']:6} left out ({row['reason']})")


def cmd_events(library, args):
    known = {event["path"]: event["label"] for event in plan.suggest_events(library)}
    for folder in args.choose:
        path = str(Path(folder).expanduser().resolve())
        if path not in known:
            raise UserError(f"{folder} isn't in the list of possible events.")
        plan.choose_event(library, path, known[path])
    for event in plan.suggest_events(library):
        print(f"[{'x' if event['chosen'] else ' '}] {event['label']}: {event['photos']} files, "
              f"{event['first']} to {event['last']}\n      {event['path']}")


def cmd_dates(library, args):
    waiting = scan.needs_help(library)
    if args.accept_all:
        scan.accept_dates(library, [row["id"] for row in waiting])
    elif args.which:
        if args.which.isdigit():
            chosen = [int(args.which)]
        else:
            folder = Path(args.which).expanduser().resolve()
            chosen = [row["id"] for row in waiting if Path(row["path"]).is_relative_to(folder)]
            if not chosen and args.date != "ok":  # nothing waiting, so change the earlier answers
                chosen = [row["id"] for row in library.db.execute(
                    "SELECT id, path FROM files WHERE present AND user_date IS NOT NULL")
                    if Path(row["path"]).is_relative_to(folder)]
        if not chosen:
            raise UserError("No photos in that folder are waiting for a date or have an answer to change.")
        if not args.date:
            raise UserError("Give a date as well, such as 2009-06-14, 2009-06, 2009 or 1980s, or 'ok' for the app's guess.")
        for form, precision in (("%Y-%m-%d", "day"), ("%Y-%m", "month"), ("%Y", "year"), ("%Ys", "decade")):
            try:
                when = datetime.strptime(args.date, form)
            except ValueError:
                continue
            scan.set_date(library, chosen, when.replace(hour=12), precision)
            break
        else:
            if args.date != "ok":
                raise UserError("Write the date like 2009-06-14, 2009-06, 2009 or 1980s, or 'ok' for the app's guess.")
            scan.accept_dates(library, chosen)
        print(f"Updated {len(chosen)}.")
    folders = defaultdict(list)
    for row in scan.needs_help(library):
        folders[str(Path(row["path"]).parent)].append(row)
    for folder, rows in folders.items():
        print(f"\n{folder}  ({len(rows)} waiting)")
        for row in rows if args.all else rows[:3]:
            print(f"{row['id']:6} {Path(row['path']).name}\n       {row['date_problem']}")
        if len(rows) > 3 and not args.all:
            print(f"       ...and {len(rows) - 3} more (add --all to see them)")


def cmd_preview(library, args):
    result = plan.make_plan(library)
    for folder, count in result.folders().items():
        print(f"{count:6} {folder}")
    print(f"\n{len(result.items)} to copy ({result.bytes_needed() / 1e6:.0f} MB), {len(result.duplicates)} extra copies "
          f"skipped, {len(result.waiting)} waiting for a date, {len(result.already_done)} already done")


def cmd_copy(library, args):
    report = organize.copy_plan(library, plan.make_plan(library), show_progress)
    print(f"Copied {report.copied}. Saved a corrected date in {report.dates_saved}.")
    if report.dates_not_saved:
        print(f"{report.dates_not_saved} are a type that can't hold a corrected date; it's in the file name instead.")
    for path, why in report.failed:
        print(f"Not copied: {path}: {why}")
    return 1 if report.failed else 0


def cmd_check(library, args):
    report = organize.check(library, plan.make_plan(library), not args.quick, show_progress)
    print(f"{report.safe} of {report.found} photos and videos are in the library. {report.waiting} waiting for a date.")
    for title, entries in (("Not copied", report.not_copied), ("Missing from the library", report.missing),
                           ("Changed since copying", report.changed),
                           ("Couldn't be read", [f"{p}: {why}" for p, why in report.unreadable])):
        for entry in entries:
            print(f"{title}: {entry}")
    print("Everything is accounted for." if report.all_safe else "Keep the originals until the above is sorted out.")
    return 0 if report.all_safe else 1


def cmd_report(library, args):
    result = plan.make_plan(library)
    path = Path(args.file).expanduser() if args.file else library.folder / "report.csv"
    rows = report.rows(library, result)
    report.write_csv(rows, path)
    for title, counts in report.summary(rows).items():
        print(f"\n{title}")
        for name, count in counts:
            print(f"{count:6} {name}")
    print("\nWorth checking")
    for line in report.worth_checking(library, result) or ["Nothing stood out."]:
        print(f"  - {line}")
    print(f"\nEvery file is listed in {path}")


def cmd_undo(library, args):
    report = organize.undo_last(library, show_progress)
    print(f"Removed {report.removed} copies.")
    for path, why in report.kept:
        print(f"Kept {path}: {why}")


def cmd_settings(library, args):
    for change in args.changes:
        name, _, value = change.partition("=")
        if not hasattr(library.settings, name):
            raise UserError(f"There's no setting called {name}.")
        if name == "layout":
            if value not in LAYOUTS:
                raise UserError(f"Layout can be: {', '.join(LAYOUTS)}.")
        elif value not in ("on", "off"):
            raise UserError(f"Use {name}=on or {name}=off.")
        else:
            value = value == "on"
        setattr(library.settings, name, value)
    if args.changes:
        library.save_settings()
        scan.update_dates(library)
    for name, value in vars(library.settings).items():
        print(f"{name} = {({True: 'on', False: 'off'}).get(value, value)}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="photo_organizer", description=__doc__)
    parser.add_argument("library", help="folder for the tidy library")
    commands = parser.add_subparsers(required=True, metavar="command")

    def command(name, run, help):
        sub = commands.add_parser(name, help=help)
        sub.set_defaults(run=run)
        return sub

    command("scan", cmd_scan, "look for photos").add_argument("folders", nargs="*", help="messy folders to add")
    command("events", cmd_events, "list possible events").add_argument("--choose", nargs="+", default=[], metavar="FOLDER")
    sub = command("dates", cmd_dates, "list photos whose date needs checking, or set one")
    sub.add_argument("which", nargs="?", help="a photo's number, or a folder to answer for everything waiting in it")
    sub.add_argument("--all", action="store_true", help="list every photo")
    sub.add_argument("date", nargs="?", help="like 2009-06-14, 2009-06, 2009 or 1980s, or 'ok' to use the app's guess")
    sub.add_argument("--accept-all", action="store_true", help="use the best guess for all of them")
    command("preview", cmd_preview, "show what copying would do")
    command("copy", cmd_copy, "copy photos into the library")
    command("check", cmd_check, "confirm everything arrived").add_argument("--quick", action="store_true")
    command("report", cmd_report, "explain what happened to every file, as a spreadsheet").add_argument("file", nargs="?")
    command("undo", cmd_undo, "remove the copies made by the last run")
    command("settings", cmd_settings, "show or change settings").add_argument("changes", nargs="*", metavar="NAME=VALUE")

    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # Windows consoles may not be able to show every file name
        stream.reconfigure(errors="replace")
    try:
        with Library(args.library) as library:
            return args.run(library, args) or 0
    except UserError as e:
        print(e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
