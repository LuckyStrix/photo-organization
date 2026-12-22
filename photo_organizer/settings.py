"""Everything the user can switch on or off. Saved with each library."""

import json
from dataclasses import asdict, dataclass, fields

LAYOUTS = {
    "albums": "Albums get their own folder, everything else goes by month",
    "month": "One folder per month",
    "year": "One folder per year",
}


@dataclass
class Settings:
    layout: str = "albums"
    preselect_events: bool = True         # start with folders like "2009-06 Lake Trip" as event albums
    suggest_events: bool = True           # point out days with many photos that aren't in an album
    rename_files: bool = True             # 2009-06-14_153022.jpg instead of IMG_0412.JPG
    camera_in_names: bool = False         # adds the camera: 2009-06-14_153022_Canon.jpg
    save_dates_in_photos: bool = True     # write corrected dates into the copies
    copy_sidecars: bool = True            # keep .xmp, .aae and Google .json files with their photo
    flag_date_conflicts: bool = True      # ask when a photo's dates disagree
    hold_unsure_dates: bool = True        # wait for an answer instead of using "Date Unknown"
    find_damaged: bool = True             # look for photos that are cut short or don't open
    find_similar: bool = True             # look for smaller or turned copies, and photos taken moments apart
    find_junk: bool = True                # look for screenshots, tiny pictures and blank photos
    use_ai: bool = False                  # also recognize receipts, documents and memes, with a model that's downloaded once
    convert_heic: bool = False            # put a JPG beside each iPhone photo
    incoming: str = ""                    # a folder to look in for new photos whenever the app opens

    def __post_init__(self):
        if self.layout not in LAYOUTS:
            self.layout = "albums"


def load(db):
    known = {f.name for f in fields(Settings)}
    saved = {row["key"]: json.loads(row["value"]) for row in db.execute("SELECT key, value FROM settings")}
    return Settings(**{k: v for k, v in saved.items() if k in known})


def save(db, settings):
    with db:
        db.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)",
                       [(k, json.dumps(v)) for k, v in asdict(settings).items()])
