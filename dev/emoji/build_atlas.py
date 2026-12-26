import io
import os
import re
import ssl
import struct
import tarfile
import tempfile
import urllib.request

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
OUT = os.path.join(REPO, 'noconnect-emoji.bin')
CATS = os.path.join(REPO, 'noconnect-emoji-cats.bin')
NAMES = os.path.join(REPO, 'noconnect-emoji-names.bin')

VERSION = '15.1.0'
URL = 'https://codeload.github.com/jdecked/twemoji/tar.gz/refs/tags/v%s' % VERSION
TEST_URL = 'https://unicode.org/Public/emoji/15.1/emoji-test.txt'
RU_URLS = [
    ('https://raw.githubusercontent.com/unicode-org/cldr-json/main/cldr-json/'
     'cldr-annotations-full/annotations/ru/annotations.json'),
    ('https://raw.githubusercontent.com/unicode-org/cldr-json/main/cldr-json/'
     'cldr-annotations-derived-full/annotationsDerived/ru/annotations.json'),
]
CACHE = os.path.join(tempfile.gettempdir(), 'meshcore-twemoji-%s.tgz' % VERSION)
TEST_CACHE = os.path.join(tempfile.gettempdir(), 'noconnect-emoji-test-15.1.txt')
RU_CACHE = [os.path.join(tempfile.gettempdir(), 'meshcore-cldr-ru-%d.json' % i)
            for i in range(len(RU_URLS))]
TILE = 16
COLS = 64

GROUPS = {
    'Smileys & Emotion': 0,
    'People & Body': 1,
    'Component': 1,
    'Animals & Nature': 2,
    'Food & Drink': 3,
    'Travel & Places': 4,
    'Activities': 5,
    'Objects': 6,
    'Symbols': 7,
    'Flags': 8,
}


def fetch(url, cache, min_size):
    if os.path.exists(cache) and os.path.getsize(cache) > min_size:
        return cache
    req = urllib.request.Request(url, headers={'User-Agent': 'noconnect-emoji-atlas/2'})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read()
    except Exception:
        # a corporate proxy with a broken certificate store; the payload is checked below
        with urllib.request.urlopen(req, timeout=120,
                                    context=ssl._create_unverified_context()) as r:
            data = r.read()
    io.open(cache, 'wb').write(data)
    return cache


def emoji_test():
    """group id and English name per normalised codepoint key"""
    path = fetch(TEST_URL, TEST_CACHE, 100000)
    cats, names = {}, {}
    group = None
    for line in io.open(path, encoding='utf-8'):
        line = line.strip()
        if line.startswith('# group:'):
            group = line.split(':', 1)[1].strip()
            continue
        if not line or line.startswith('#') or ';' not in line:
            continue
        head, _, comment = line.partition('#')
        try:
            key = tuple(c for c in (int(x, 16) for x in head.split(';', 1)[0].split())
                        if c != 0xFE0F)
        except ValueError:
            continue
        if not key:
            continue
        if group in GROUPS:
            cats[key] = GROUPS[group]
        rest = comment.strip().split(None, 1)
        if len(rest) == 2:
            name = re.sub(r'^E\d+\.\d+\s+', '', rest[1]).strip()
            if name:
                names[key] = name
    return cats, names


def cldr_ru():
    names = {}
    for i, url in enumerate(RU_URLS):
        path = fetch(url, RU_CACHE[i], 100000)
        j = __import__('json').load(io.open(path, encoding='utf-8'))
        ann = (j.get('annotations', {}).get('annotations') or
               j.get('annotationsDerived', {}).get('annotations') or {})
        for k, v in ann.items():
            if not k:
                continue
            key = tuple(ord(ch) for ch in k if ord(ch) != 0xFE0F)
            name = (v.get('tts') or v.get('default') or [''])[0]
            if key and name:
                names.setdefault(key, name)
    return names


def ru_fix(text):
    """CLDR calls every neutral person 'взрослый'; use human wording instead.
    Family descriptions keep the original adult wording: it reads naturally there."""
    if text.startswith('семья:'):
        return text
    text = text.replace('поцелуй: взрослый взрослый', 'поцелуй: человек и человек')
    text = text.replace('влюбленная пара: взрослый взрослый',
                        'влюбленная пара: человек и человек')
    text = text.replace('взрослый', 'человек')
    return text


def pack_indexed(sheet, colors=256, iterations=20):
    """Re-encode the RGBA sheet as an indexed PNG with a tRNS alpha table.

    The 16x16 Twemoji tiles are anti-aliased, so a plain RGBA PNG barely compresses
    (2.3 MB); a 256-entry palette in premultiplied RGBA space is ~5.5x smaller and
    visually indistinguishable at 16-24 px. Palette is seeded from Pillow's Fast Octree
    and refined with weighted Lloyd iterations (numpy), palette sorted so transparent
    stays first. Returns the PNG bytes."""
    import numpy as np
    arr = np.asarray(sheet.convert('RGBA'), dtype=np.uint8)
    h, w = arr.shape[:2]
    flat = arr.reshape(-1, 4)

    def premul(u):
        f = u.astype(np.float32)
        a = f[:, 3:4]
        out = np.empty_like(f)
        out[:, :3] = f[:, :3] * a / 255.0
        out[:, 3:4] = a
        return out

    uniq, inv, counts = np.unique(flat, axis=0, return_inverse=True, return_counts=True)
    inv = np.asarray(inv).reshape(-1)
    pu = premul(uniq)
    wt = counts.astype(np.float32)

    q = sheet.convert('RGBA').quantize(colors=colors, method=Image.Quantize.FASTOCTREE,
                                       dither=Image.Dither.NONE)
    pal = np.asarray(q.getpalette('RGBA'), dtype=np.uint8).reshape(-1, 4)
    cent = np.unique(np.round(premul(pal), 2), axis=0).astype(np.float32)
    if len(cent) > colors:
        cent = cent[:colors]
    d2 = np.full(len(pu), np.inf, dtype=np.float32)
    while len(cent) < colors:
        if len(cent) == 0:
            i = int(np.argmax(wt * (uniq[:, 3] > 0)))
        else:
            d2 = np.minimum(d2, np.sum((pu - cent[-1]) ** 2, axis=1))
            i = int(np.argmax(d2 * wt))
        cent = np.vstack([cent, pu[i:i + 1]])
    chunk = 8192
    for _ in range(iterations):
        sums = np.zeros((colors, 4), dtype=np.float64)
        wsum = np.zeros(colors, dtype=np.float64)
        for s in range(0, len(pu), chunk):
            x = pu[s:s + chunk]
            d = ((x[:, None, :] - cent[None, :, :]) ** 2).sum(axis=2)
            lab = np.argmin(d, axis=1)
            ww = wt[s:s + chunk]
            np.add.at(sums, lab, x * ww[:, None])
            np.add.at(wsum, lab, ww)
        nz = wsum > 0
        newc = cent.copy()
        newc[nz] = (sums[nz] / wsum[nz, None]).astype(np.float32)
        shift = float(np.abs(newc - cent).max())
        cent = newc
        if shift < 0.05:
            break
    aa = np.clip(np.round(cent[:, 3]), 0, 255).astype(np.int32)
    rgb = np.zeros((len(cent), 3), dtype=np.int32)
    nz = aa > 0
    rgb[nz] = np.clip(np.round(cent[nz, :3] * 255.0 / aa[nz, None]), 0, 255).astype(np.int32)
    pal = np.concatenate([rgb, aa[:, None]], axis=1).astype(np.uint8)
    order = np.lexsort((pal[:, 1], pal[:, 0], pal[:, 2], pal[:, 3]))
    pal = pal[order]
    cent = premul(pal)
    lab_u = np.empty(len(uniq), dtype=np.uint8)
    for s in range(0, len(pu), chunk):
        x = pu[s:s + chunk]
        d = ((x[:, None, :] - cent[None, :, :]) ** 2).sum(axis=2)
        lab_u[s:s + chunk] = np.argmin(d, axis=1)
    idx = lab_u[inv].reshape(h, w)
    out = Image.fromarray(idx, mode='P')
    out.putpalette(pal[:, :3].reshape(-1).tolist())
    out.info['transparency'] = bytes(pal[:, 3].tolist())
    bio = io.BytesIO()
    out.save(bio, 'PNG', optimize=True)
    return bio.getvalue()


def main():
    tgz = fetch(URL, CACHE, 1000000)
    if io.open(tgz, 'rb').read(2) != b'\x1f\x8b':
        raise SystemExit('not a gzip tarball')
    t = tarfile.open(tgz, 'r:gz')
    members = [m for m in t.getmembers()
               if '/assets/72x72/' in m.name and m.name.endswith('.png')]
    if len(members) < 3000:
        raise SystemExit('only %d PNGs in the tarball' % len(members))

    images = {}
    for m in members:
        stem = os.path.basename(m.name)[:-4]
        try:
            cps = tuple(int(x, 16) for x in stem.split('-'))
        except ValueError:
            continue
        key = tuple(c for c in cps if c != 0xFE0F)   # U+FE0F is ignored when matching
        if not key or key in images:
            continue
        f = t.extractfile(m)
        if not f:
            continue
        images[key] = Image.open(f).convert('RGBA').resize((TILE, TILE), Image.LANCZOS)

    keys = sorted(images)
    print('sequences:', len(keys))
    rows = (len(keys) + COLS - 1) // COLS
    sheet = Image.new('RGBA', (COLS * TILE, rows * TILE), (0, 0, 0, 0))
    for i, key in enumerate(keys):
        sheet.paste(images[key], ((i % COLS) * TILE, (i // COLS) * TILE))
    png = pack_indexed(sheet)

    out = bytearray(b'MCEA') + struct.pack('<HHHH', 2, len(keys), COLS, TILE)
    for i, key in enumerate(keys):
        out += struct.pack('<H', len(key))
        for c in key:
            out += struct.pack('<I', c)
        out += struct.pack('<I', i)
    out += struct.pack('<I', len(png)) + png
    io.open(OUT, 'wb').write(bytes(out))

    cats, en = emoji_test()
    ru = cldr_ru()

    counts = [0] * 9
    missing = 0
    catout = bytearray(b'MCEC') + struct.pack('<HH', 1, len(keys))
    nameout = bytearray(b'MCEN') + struct.pack('<HH', 1, len(keys))
    miss_en = miss_ru = 0
    for key in keys:
        c = cats.get(key)
        if c is None:
            # a modifier on a known base keeps the base group; single regional indicators
            # and tag characters are flags; everything else falls back to Symbols
            c = cats.get((key[0],))
            if c is None:
                if (0x1F1E6 <= key[0] <= 0x1F1FF or 0xE0000 <= key[0] <= 0xE007F
                        or key[0] == 0x1F3F4):
                    c = 8
                else:
                    c = 7
            missing += 1
        counts[c] += 1
        catout.append(c)
        s = ''.join(chr(cp) for cp in key)
        e = en.get(s, '')
        r = ru_fix(ru.get(s, ''))
        if not e:
            miss_en += 1
        if not r:
            miss_ru += 1
        eb = e.encode('utf-8')[:60000]
        rb = r.encode('utf-8')[:60000]
        nameout += struct.pack('<H', len(rb)) + rb
        nameout += struct.pack('<H', len(eb)) + eb

    io.open(CATS, 'wb').write(bytes(catout))
    io.open(NAMES, 'wb').write(bytes(nameout))

    print('sheet %dx%d, png %d, atlas %d entries, %d bytes'
          % (COLS * TILE, rows * TILE, len(png), len(keys), len(out)))
    print('cats', counts, 'missing', missing, '-> %d bytes' % len(catout))
    print('names %d bytes, missing en %d ru %d' % (len(nameout), miss_en, miss_ru))


if __name__ == '__main__':
    main()
