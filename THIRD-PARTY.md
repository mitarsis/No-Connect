# Third-party assets

## Twemoji (colour emoji atlas)

`noconnect-emoji.bin` is embedded into `noconnect.exe` as RCDATA resource 1001. It is the
full Twemoji 15.1.0 set: 3,838 sequences packed as 16×16 tiles into one 8-bit indexed
PNG sprite sheet (256-colour palette + tRNS alpha, ~0.4 MB) plus an index (`MCEA` v2).

- Graphics: Twemoji, https://github.com/jdecked/twemoji, assets version 15.1.0
- Licence: CC-BY 4.0, https://creativecommons.org/licenses/by/4.0/
- Generator: `dev/emoji/build_atlas.py` (see `dev/emoji/README.md`)

The atlas is data, not code: the client decodes the sheet with GDI+ and blits the tiles,
so colour emoji work on Windows 7 as well, where the system has no colour emoji font.
Emoji missing from the atlas fall back to a monochrome GDI+ glyph or a neutral face.
