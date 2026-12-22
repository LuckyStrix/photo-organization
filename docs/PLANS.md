# Plans

Photo Organizer sorts old photos into a tidy library. It isn't for viewing them.

**Left to other apps:** place names, maps, people and faces. [Immich](https://immich.app/) is free, runs on your own computer, does these well, and can show a library made by this app as an external library.

These are ideas, not promises. Each would be optional, work offline once set up, and only make suggestions.

## Video conversion

**Goal:** make old AVI, 3GP, WMV and similar videos play anywhere.

- Use ffmpeg to make an MP4 (H.264 and AAC). If the video inside is already H.264, repackage it without re-encoding.
- Keep the original beside the new file. Conversion loses some quality, so it must never replace the original.
- Afterwards, check that the length matches to within a second and that the file decodes without errors.
- Download ffmpeg only when the feature is switched on, and verify its checksum. Review the licence of the exact build first, as H.264 encoders are often GPL.

## Smaller ideas

- **Blurry photos:** measuring sharpness rated hazy mountains the same as a real accidental shot, and the AI model flagged good family photos. It needs a better method before it's worth having.
- **iCloud's `Photo Details.csv`:** could give dates to photos that have none inside.
- **Google Takeout as `.tgz`:** only `.zip` is unpacked now.
- **Damaged videos other than MP4 and MOV:** would need ffmpeg.
