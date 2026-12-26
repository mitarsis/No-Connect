# -*- coding: utf-8 -*-
"""Every tr() string has a row in g_tr (the translation table).

    python dev/harness/tr_audit.py

A string that misses the table stays Russian in English mode - that is exactly how the
menu bar kept "Нода" for months. The check is static: it reads noconnect.c, parses
the table and every tr(...) call (adjacent L"..." pieces are joined), and prints the
strings that have no row.

ok=1 when nothing is missing. Strings that are the same in both languages still need a
row (they are the table's own data), so the only allowlisted item is the emoji.
"""
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
SRC = os.path.join(REPO, "noconnect.c")

# a surrogate pair written as escapes is not a phrase: no row is needed
ALLOW = {"\U0001F600"}


def unescape(x):
    out = []
    i = 0
    while i < len(x):
        c = x[i]
        if c == '\\' and i + 1 < len(x):
            n = x[i + 1]
            if n == 'u' and i + 6 <= len(x):
                out.append(chr(int(x[i + 2:i + 6], 16)))
                i += 6
                continue
            if n == 'x':
                j = i + 2
                while j < len(x) and x[j] in '0123456789abcdefABCDEF' and j < i + 6:
                    j += 1
                out.append(chr(int(x[i + 2:j], 16)))
                i = j
                continue
            simple = {'n': '\n', 'r': '\r', 't': '\t', '\\': '\\', '"': '"'}
            out.append(simple.get(n, n))
            i += 2
            continue
        out.append(c)
        i += 1
    return ''.join(out)


def read_literal(text, i):
    """text[i] is the L of L"..." ; returns (string, index after the closing quote)."""
    j = i + 2
    while j < len(text):
        if text[j] == '\\':
            j += 2
            continue
        if text[j] == '"':
            return unescape(text[i + 2:j]), j + 1
        j += 1
    return None, j


def parse_table(text):
    rows = []
    i, n = 0, len(text)
    while i < n:
        if text[i] == '{':
            i += 1
            pieces, side = [], 0
            while i < n and text[i] != '}':
                if text[i] == 'L' and i + 1 < n and text[i + 1] == '"':
                    lit, i = read_literal(text, i)
                    pieces.append((side, lit))
                    continue
                if text[i] == ',':
                    side = 1
                i += 1
            rows.append((''.join(p for s, p in pieces if s == 0),
                         ''.join(p for s, p in pieces if s == 1)))
            continue
        i += 1
    return rows


def parse_calls(body):
    calls = []
    i = 0
    while True:
        i = body.find('tr(', i)
        if i < 0:
            return calls
        j = i + 3
        while j < len(body) and body[j] in ' \t\r\n':
            j += 1
        pieces = []
        while j < len(body) and body[j] == 'L' and j + 1 < len(body) and body[j + 1] == '"':
            lit, j = read_literal(body, j)
            pieces.append(lit)
            while j < len(body) and body[j] in ' \t\r\n':
                j += 1
        if pieces:
            calls.append(''.join(pieces))
        i = j


def main():
    s = io.open(SRC, encoding='ascii').read()
    a = s.index('static const struct { const WCHAR *ru, *en; } g_tr[] = {')
    b = s.index('\n};', a)
    rows = parse_table(s[a:b])
    ru, en = set(), set()
    dup = []
    for r, e in rows:
        if r in ru:
            dup.append(r)
        ru.add(r)
        en.add(e)

    calls = parse_calls(s[b + 3:])
    hub = os.path.join(REPO, "hub_client.c")
    if os.path.exists(hub):
        calls += parse_calls(io.open(hub, encoding="ascii").read())
    missing = {}
    for t in calls:
        if any(0xD800 <= ord(c) <= 0xDFFF for c in t):
            continue                     # an emoji written as a surrogate pair
        if t and t not in ru and t not in en:
            missing[t] = missing.get(t, 0) + 1

    # The settings labels (g_set_items) and hover hints (g_set_hints) are translated at
    # runtime by translate_texts() / tip_add(), not through a tr(L"...") call in the
    # source, so the static call scan above never sees them: check their texts too.
    table_missing = {}
    table_texts = 0
    for marker in ('g_set_items[] = {', 'g_set_hints[] = {'):
        ta = s.index(marker, b)
        tb = s.index('\n};', ta)
        for r, e in parse_table(s[ta:tb]):
            t = r or e                          # label in field 0, hint in field 1
            if t and any(ord(c) > 127 for c in t):
                table_texts += 1
                if t not in ru:
                    table_missing[t] = table_missing.get(t, 0) + 1

    print("table rows: %d, tr() calls: %d, distinct: %d" % (len(rows), len(calls), len(set(calls))))
    if dup:
        print("duplicate ru rows: %d (first: %r)" % (len(dup), dup[0][:60]))
    bad = {t: n for t, n in missing.items() if t not in ALLOW}
    for t, n in sorted(bad.items(), key=lambda kv: -kv[1]):
        print("  %2d  %s" % (n, t[:100].replace("\n", " ")))
    for t in sorted(table_missing):
        print("  table: %s" % t[:100].replace("\n", " "))
    if not bad:
        print("every tr() string has a row (allowlisted: %d)" % len(missing))
    if not table_missing:
        print("every settings label and hint has a row (%d texts)" % table_texts)
    ok = not bad and not table_missing
    print("ok=%d" % (1 if ok else 0))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
