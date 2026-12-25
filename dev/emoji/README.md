# Colour emoji atlas

`noconnect-emoji.bin` is embedded into `noconnect.exe` (RCDATA id 1001),
`noconnect-emoji-cats.bin` as id 1003 and `noconnect-emoji-names.bin` as id 1004; the client
stays a single exe and needs no sidecar files.

- Source graphics: Twemoji 15.1.0, https://github.com/jdecked/twemoji
- Categories: Unicode emoji-test.txt 15.1, https://unicode.org/Public/emoji/15.1/emoji-test.txt
- Names: emoji-test.txt (English) and CLDR annotations ru / annotationsDerived ru,
  https://github.com/unicode-org/cldr-json
- Licence: CC-BY 4.0 (see `THIRD-PARTY.md`)
- Coverage: every emoji sequence in the Twemoji release (3,838), 16×16 tiles in one PNG
  sprite sheet, 64 columns. The PNG is 8-bit indexed with a 256-entry palette + tRNS
  alpha table (quantised in premultiplied RGBA space by `pack_indexed()`): ~0.4 MB
  instead of 2.3 MB for a plain RGBA sheet, visually the same at 16–24 px.
- Format v2: `MCEA`, u16 version 2, u16 count, u16 columns, u16 tile size; per entry
  `u16 ncp`, `u32 codepoints[ncp]` (U+FE0F stripped), `u32 tile`; then `u32 png size`
  and the PNG bytes.
- Categories v1: `MCEC`, u16 version 1, u16 count, then one byte per atlas entry in the
  same order: 0 Smileys & Emotion, 1 People & Body (and Component), 2 Animals & Nature,
  3 Food & Drink, 4 Travel & Places, 5 Activities, 6 Objects, 7 Symbols, 8 Flags. The
  client builds one item list per category for the palette tabs; a bare regional
  indicator (1F1E6..1F1FF alone) is skipped there so the Flags tab holds real flags.
- Names v1: `MCEN`, u16 version 1, u16 count, then per entry `u16 ru_len` + UTF-8,
  `u16 en_len` + UTF-8. Missing names fall back to the codepoint in the palette status
  line.
- At runtime GDI+ decodes the sheet once, the client converts it to a premultiplied
  32bpp DIB and blits each tile with `AlphaBlend`; larger text sizes fall back to GDI+.
  Matching ignores U+FE0F on both sides and takes the longest sequence, so a ZWJ family
  or a skin-tone variant is one glyph.

Regenerate (optional; the generated files are committed):

```
python -m pip install pillow numpy
python dev/emoji/build_atlas.py
```

The script downloads the Twemoji release tarball and emoji-test.txt into the temp folder
(cached), packs every `assets/72x72/*.png` at 16×16 and rewrites both `noconnect-emoji.bin`
and `noconnect-emoji-cats.bin`. If your Python cannot verify the CDN certificate (a
corporate proxy), it retries without verification.

Emoji that are not in the atlas are not lost: the client falls back to the GDI+ font
(Segoe UI Emoji when the system has it), then to its own neutral face.
