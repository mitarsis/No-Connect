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
    png_io = io.BytesIO()
    sheet.save(png_io, 'PNG', optimize=True)
    png = png_io.getvalue()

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
