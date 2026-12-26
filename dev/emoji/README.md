# Colour emoji atlas

The generated files are committed and embedded into `noconnect.exe`: `noconnect-emoji.bin`
(RCDATA 1001), `noconnect-emoji-cats.bin` (1003), `noconnect-emoji-names.bin` (1004) — the client
stays one exe with no sidecar files.

- Source: Twemoji 15.1.0 (https://github.com/jdecked/twemoji), CC-BY 4.0 (`THIRD-PARTY.md`);
  categories from Unicode `emoji-test.txt` 15.1; names from `emoji-test.txt` (EN) and CLDR
  annotations ru / annotationsDerived ru.
- Coverage: all 3,838 Twemoji sequences, 16×16 tiles in one 64-column PNG (1024×960). The PNG is
  8-bit indexed (256-colour palette + tRNS alpha), quantised in premultiplied RGBA space by
  `pack_indexed()`: ~0.4 MB instead of 2.3 MB for a plain RGBA sheet, visually the same at 16–24 px.
- Formats: atlas `MCEA` v2 — u16 version 2, count, columns, tile; per entry `u16 ncp`,
  `u32 codepoints[ncp]` (U+FE0F stripped), `u32 tile`; then `u32 png size` + PNG bytes. Categories
  `MCEC` v1 — one byte per entry (0 Smileys & Emotion, 1 People & Body/Component, 2 Animals & Nature,
  3 Food & Drink, 4 Travel & Places, 5 Activities, 6 Objects, 7 Symbols, 8 Flags; bare regional
  indicators are skipped in the palette). Names `MCEN` v1 — per entry `u16 ru_len` + UTF-8,
  `u16 en_len` + UTF-8.
- Runtime: GDI+ decodes the sheet once; the client converts it to a premultiplied 32bpp DIB and
  blits tiles with `AlphaBlend` (larger text sizes fall back to GDI+). Matching ignores U+FE0F on
  both sides and takes the longest sequence, so a ZWJ family or skin-tone variant is one glyph.
  Missing emoji fall back to the GDI+ font (Segoe UI Emoji when present), then to the client's
  neutral face.

Regenerate (optional):

```bat
python -m pip install pillow numpy
python dev/emoji/build_atlas.py
```

The script downloads Twemoji, `emoji-test.txt` and CLDR into the temp cache (retrying without
certificate verification if the proxy breaks it), packs every `assets/72x72/*.png` at 16×16 and
rewrites all three `.bin` files.
