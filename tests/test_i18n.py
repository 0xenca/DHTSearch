#!/usr/bin/env python3
"""Languages of the web (static/i18n.js): every text marked in the pages has its Spanish translation, with the same values, and none is left over.
Reads the files (no browser, no network)."""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STR = r'"(?:[^"\\]|\\.)*"'
FAILS = []


def ok(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        FAILS.append(what)


def read(name):
    with open(os.path.join(ROOT, "static", name), encoding="utf-8") as fh:
        return fh.read()


def template(src, i):
    """Key of the template that starts after the backtick at src[i]: each ${...} (which may hold other templates) becomes {n}."""
    out, n = "", 0
    while src[i] != "`":
        if src[i] == "\\":
            out += {"n": "\n"}.get(src[i + 1], src[i + 1])
            i += 2
        elif src.startswith("${", i):
            i, out, n = expression(src, i + 2), out + "{%d}" % n, n + 1
        else:
            out += src[i]
            i += 1
    return out, i + 1


def expression(src, i):
    depth = 0
    while True:
        c = src[i]
        if c == "}" and depth == 0:
            return i + 1
        if c == "`":
            i = template(src, i + 1)[1]
            continue
        if c in "\"'":
            i = re.compile(r"(?:[^%s\\]|\\.)*" % c).match(src, i + 1).end()
        depth += (c == "{") - (c == "}")
        i += 1


def keys_of(src):
    keys = {json.loads(m[1]) for m in re.finditer(r"\b[TN]\((%s)\)" % STR, src)}
    keys |= {json.loads(x) for m in re.finditer(r"\bT\([^()\"`]*\? (%s) : (%s)\)" % (STR, STR), src) for x in m.groups()}
    keys |= {template(src, m.end())[0] for m in re.finditer(r"\bT`", src)}
    for m in re.finditer(r"\bplural\((?:[^()]|\([^()]*\))*?, \"([^\"]+)\"\)", src):
        keys |= {m[1], m[1] + "s"}
    return keys


def html_keys(src):
    keys = {m[1].strip() for m in re.finditer(r"<[^>]*\sdata-t(?=[\s>])[^>]*>([^<]+)", src)}
    for m in re.finditer(r"<[^>]*\sdata-t-attr=\"([^\"]+)\"[^>]*>", src):
        keys |= {re.search(r"\s%s=\"([^\"]*)\"" % a, m[0])[1] for a in m[1].split(",")}
    return keys


used = {}
for f in ("core.js", "search.js", "stats.js", "torrent.js"):
    for k in keys_of(read(f)):
        used.setdefault(k, f)
for f in ("index.html", "torrent.html"):
    for k in html_keys(read(f)):
        used.setdefault(k, f)
block = re.search(r"^const ES = \{\n(.*?)^\};", read("i18n.js"), re.S | re.M)[1]
pairs = [(json.loads(a), json.loads(b)) for a, b in re.findall(r"^  (%s): (%s),?$" % (STR, STR), block, re.M)]
es = dict(pairs)

ok(len(used) > 600, f"texts found in the pages: {len(used)}")
ok(len(pairs) == len(block.strip().split("\n")) == len(es), "the dictionary has one well-formed line per text, no duplicates")
missing = sorted(set(used) - set(es))
ok(not missing, "every text has its translation" + "".join(f"\n         {used[k]}: {k!r}" for k in missing[:20]))
left = sorted(set(es) - set(used))
ok(not left, "no translation is left over" + "".join(f"\n         {k!r}" for k in left[:20]))
holes = [k for k, v in es.items() if sorted(set(re.findall(r"\{\d+\}", k))) != sorted(set(re.findall(r"\{\d+\}", v)))]
ok(not holes, f"translations keep every value {holes[:5]}")
edges = [k for k, v in es.items() if (k[:1] == " ", k[-1:] == " ") != (v[:1] == " ", v[-1:] == " ")]
ok(not edges, f"translations keep the spaces at the ends {edges[:5]}")
sys.path.insert(0, ROOT)
from textutil import AGE_BUCKETS, ALL_CATEGORIES  # noqa: E402
server = re.search(r"^const SERVER_ES = \{\n(.*?)^\};", read("i18n.js"), re.S | re.M)[1]
ok(all(json.dumps(x) + ":" in server for x in [*ALL_CATEGORIES, *(b[0] for b in AGE_BUCKETS)]), "categories and age ranges of the server are translated")
for f in ("index.html", "torrent.html"):
    src = read(f)
    ok(src.index("/static/i18n.js") < src.index("</head>") and 'id="lang"' in src, f"{f}: i18n.js in the head and the language selector")

print("\n" + ("ALL OK" if not FAILS else f"{len(FAILS)} FAILED"))
sys.exit(1 if FAILS else 0)
