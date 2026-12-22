# Plans

Designs for features that aren't built yet. Each is optional, works offline once set up, and only makes suggestions: the user confirms before any name or folder changes.

## 1. Event grouping

**Goal:** suggest "these 84 photos from 12–15 July look like one event" for photos not already in a chosen event.

1. Sort photos that have an exact time. Skip approximate dates.
2. Start a new group after a gap of more than 6 hours, or after a jump of more than 50 km when both photos have GPS.
3. Join neighbouring groups that are less than 36 hours apart if both are more than 50 km from home. This turns a trip into one event. "Home" is the place with photos on the most different days, and the user can correct it.
4. Suggest groups of 15 or more photos, or those well above that person's normal photos per day.
5. Let the user name, merge, split or ignore each one. Offer a starting name from the place and date.

**Fits in:** an album is currently made of old folders. It would also need to be able to list individual files. No new dependencies.

**Risks:** cameras with different clocks split an event, so clock fixes should come first. The limits above are starting points to test on real collections.

## 2. Place names from GPS (reverse geocoding)

**Goal:** turn coordinates into "Lake Tahoe, California".

- Use the [GeoNames](https://www.geonames.org/) list of towns with over 1,000 people, stored with the app. Online services would mean sending out where a family has been.
- Load it into SQLite and look up the nearest town within a small latitude and longitude box, widening the box if it's empty.
- Beyond about 30 km from any town, say "near" or give only the region.
- Store the result per photo. Optionally write it to the copy's `XMP-photoshop:City`, `State` and `Country`.

**Risks:** the nearest town isn't always the name people use, so names must be editable. GeoNames is CC BY, so the app must credit it.

## 3. Location grouping

**Goal:** a "Places" view, and better event suggestions.

- Group coordinates with DBSCAN using real-world distance, about 1 km apart and at least 5 photos. It doesn't need to know the number of places in advance and ignores one-offs.
- Name each group with section 2, and let the user rename it ("Grandma's house").
- Photos without GPS can borrow a place from another photo taken within an hour, marked as a guess and never written to the file.

**Build after** section 2.

## 4. Face grouping

**Goal:** name a person once and find every photo of them.

1. Find faces, then turn each into a list of numbers (an embedding) with a small ONNX model. OpenCV's YuNet and SFace are the first candidates. Check the licence of the model weights, not only the code, before choosing.
2. Group similar embeddings, set strictly: two groups for one person are easy to merge, while two people in one group is hard to fix.
3. Show the largest groups first and ask "Who is this?". Offer uncertain matches as yes or no questions.
4. Treat confirmed faces as examples. Never undo a person's answer when regrouping.
5. Optionally write names to the copies as `XMP-iptcExt:PersonInImage`.

**Privacy:** face data can identify people, including children. Keep it off by default, only on this computer, in its own database file, with a "Delete all face data" button. Never include it in logs or bug reports.

**Risks:** children change quickly, so expect several groups per child, and use dates when suggesting merges. Accuracy varies between groups of people, so uncertain matches must always be asked about. Large collections could take hours, so it needs to pause and resume.

## 5. Video conversion

**Goal:** make old AVI, 3GP, WMV and similar videos play anywhere.

- Use ffmpeg to make an MP4 (H.264 and AAC). If the video inside is already H.264, repackage it without re-encoding.
- Keep the original beside the new file. Conversion loses some quality, so it must never replace the original.
- Afterwards, check that the length matches to within a second and that the file decodes without errors.
- Download ffmpeg only when the feature is switched on, and verify its checksum. Review the licence of the exact build first, as H.264 encoders are often GPL.

## 6. Smaller ideas

- **Blurry photos:** measuring sharpness rated hazy mountains the same as a real accidental shot, and the AI model flagged good family photos. It needs a better method before it's worth having.
- **iCloud's `Photo Details.csv`:** could give dates to photos that have none inside.
- **Google Takeout as `.tgz`:** only `.zip` is unpacked now.
- **Damaged videos other than MP4 and MOV:** would need ffmpeg.

## Suggested order

Event grouping by time, then place names, location grouping, and faces. Video conversion is independent.
