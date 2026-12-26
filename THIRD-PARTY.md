# Third-party assets

## Twemoji (colour emoji atlas)

`noconnect-emoji.bin` (RCDATA 1001 in `noconnect.exe`) contains all 3,838 Twemoji 15.1.0 sequences
as 16×16 tiles in one 8-bit indexed PNG (256-colour palette + tRNS alpha, ~0.4 MB) plus the `MCEA`
v2 index. Embedded names and categories come from Unicode `emoji-test.txt` 15.1 and CLDR (ru).

- Graphics: Twemoji, https://github.com/jdecked/twemoji, assets version 15.1.0
- Licence: CC-BY 4.0, https://creativecommons.org/licenses/by/4.0/
- Generator: `dev/emoji/build_atlas.py` (see `dev/emoji/README.md`)

The atlas is data, not code: the client decodes the sheet with GDI+ and blits tiles, so colour
emoji work on Windows 7 where the system has no colour emoji font. Missing emoji fall back to a
GDI+ glyph (Segoe UI Emoji when present) or the client's neutral face.
