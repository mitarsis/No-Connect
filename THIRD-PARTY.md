# Third-party assets

## Twemoji (colour emoji atlas)

`meshcore-emoji.bin` is embedded into `meshcore-gui.exe` as RCDATA resource 1001. It is the
full Twemoji 15.1.0 set: 3,838 sequences packed as 16×16 tiles into one PNG sprite sheet
plus an index (`MCEA` v2).

- Graphics: Twemoji, https://github.com/jdecked/twemoji, assets version 15.1.0
- Licence: CC-BY 4.0, https://creativecommons.org/licenses/by/4.0/
- Generator: `dev/emoji/build_atlas.py` (see `dev/emoji/README.md`)

The atlas is data, not code: the client decodes the sheet with GDI+ and blits the tiles,
so colour emoji work on Windows 7 as well, where the system has no colour emoji font.
Emoji missing from the atlas fall back to a monochrome GDI+ glyph or a neutral face.

## Noto Emoji (optional, not embedded in current builds)

`NotoEmoji.ttf` is kept in the repository as the monochrome vector alternative (and the
fallback channel): when it is embedded as RCDATA 1002, the client loads it through a GDI+
private font collection and draws every emoji as a vector glyph in the text colour. It is
not embedded in the current build; switching back is one block in `build-gui-msvc.bat`.

- Font: Noto Emoji (variable), Google, https://fonts.google.com/noto/specimen/Noto+Emoji
- Licence: SIL Open Font License 1.1, full text in `docs/OFL-NotoEmoji.txt`
- Not modified; kept as downloaded.
