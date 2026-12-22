"""Command line, mainly for development. The desktop app will use the same functions."""

import argparse
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from . import albums, organize, plan, report, scan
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


def cmd_albums(library, args):
    type = albums.SUBJECT if args.subject else albums.EVENT if args.event else None
    by_year = False if args.one_folder else True if args.by_year else None
    if args.add or args.remove:
        known = {c["path"]: c for c in albums.candidates(library)}
        folders = [str(Path(folder).expanduser().resolve()) for folder in args.add or args.remove]
        for folder in folders:
            if folder not in known:
                raise UserError(f"{folder} isn't in the list of folders that could be albums.")
        if args.remove:
            albums.assign(library, folders, None)
        elif args.number:
            albums.assign(library, folders, args.number)
        else:
            args.number = albums.create(library, folders, args.name or known[folders[0]]["label"])
    changes = {"name": args.name, "type": type, "by_year": by_year}
    if any(value is not None for value in changes.values()):
        if not args.number:
            raise UserError("Say which album to change, with its number.")
        albums.edit(library, args.number, **changes)

    found = albums.candidates(library)
    print("Albums")
    for album in albums.albums(library):
        filed = "" if album["type"] == albums.EVENT else ", inside each year" if album["by_year"] else ", one folder for all years"
        print(f"{album['id']:4} {album['name']}  ({album['type']}{filed})")
        for folder in album["folders"]:
            print(f"       {folder}")
    print("\nOther folders that could be albums")
    for c in found:
        if not c["album_id"]:
            span = f", {c['first']} to {c['last']}" if c["first"] else ""
            print(f"     {c['label']}: {c['photos']} files{span}\n       {c['path']}")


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
    sub = command("albums", cmd_albums, "list albums, or make and change them")
    sub.add_argument("number", nargs="?", type=int, help="the album to change, or to add folders to")
    group = sub.add_mutually_exclusive_group()
    group.add_argument("--add", nargs="+", metavar="FOLDER", help="put folders in an album (a new one, unless you give a number)")
    group.add_argument("--remove", nargs="+", metavar="FOLDER", help="these folders aren't an album")
    sub.add_argument("--name")
    group = sub.add_mutually_exclusive_group()
    group.add_argument("--event", action="store_true", help="filed by date")
    group.add_argument("--subject", action="store_true", help="filed by name, such as a car or a pet")
    group = sub.add_mutually_exclusive_group()
    group.add_argument("--by-year", action="store_true", help="file a subject inside each year")
    group.add_argument("--one-folder", action="store_true", help="keep a subject together across all years")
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
