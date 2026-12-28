#!/usr/bin/env python3
"""Languages of the web (static/i18n.js, and i18n-admin.js for the panel): every text marked in the pages, and every text the server
writes for the admin, has its Spanish translation, with the same values, and none is left over. Reads the files (no browser, no network)."""
import ast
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


def template_of(node, values):
    """The text of a Python expression as a template: f"a {x} b" and "a " + x + " b" are "a {0} b"."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(template_of(v, values) for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return template_of(node.left, values) + template_of(node.right, values)
    values.append(node)
    return "{%d}" % (len(values) - 1)


def sentences(name, functions=None):
    """{text: line} of the sentences (with a space) a module writes, all of it or only some functions; not docstrings nor the log."""
    with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    out = {}

    def visit(node):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and getattr(node.func.value, "id", "") == "log":
            return
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return
        if isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp)):
            values = []
            text = template_of(node, values)
            if " " in text.strip() and re.search("[a-z]", text):
                out.setdefault(text, node.lineno)
            for v in values:
                if v is not node:
                    visit(v)
            return
        for child in ast.iter_child_nodes(node):
            visit(child)

    for node in ast.walk(tree) if functions else [tree]:
        if not functions or isinstance(node, ast.FunctionDef) and node.name in functions:
            for child in ast.iter_child_nodes(node):
                visit(child)
    return out


def dictionary(file, start):
    """Pairs of the block that starts with this line, one entry per line."""
    block = re.search("^" + re.escape(start) + r"\n(.*?)^\}", read(file), re.S | re.M)[1]
    pairs = [(json.loads(a), json.loads(b)) for a, b in re.findall(r"^  (%s): (%s),?$" % (STR, STR), block, re.M)]
    ok(len(pairs) == len(block.strip().split("\n")) == len(dict(pairs)), f"{file}, {start}: one well-formed line per text, no duplicates")
    return dict(pairs)


used, panel = {}, {}
for f in ("core.js", "search.js", "stats.js", "torrent.js", "i18n.js"):
    for k in keys_of(read(f)) - {"text", "text {0}"}:        # the examples of its comment
        used.setdefault(k, f)
for f in ("index.html", "torrent.html"):
    for k in html_keys(read(f)):
        used.setdefault(k, f)
for k in keys_of(read("admin.js")) - set(used):
    panel[k] = "admin.js"
es, es_panel, es_server = dictionary("i18n.js", "const ES = {"), dictionary("i18n-admin.js", "Object.assign(ES, {"), \
    dictionary("i18n-admin.js", "const ADMIN_SERVER_ES = {")

ok(len(used) > 600 and len(panel) > 450, f"texts found in the pages: {len(used)}, in the admin panel: {len(panel)}")
for name, texts, spanish in (("pages", used, es), ("admin panel", panel, es_panel)):
    missing = sorted(set(texts) - set(spanish))
    ok(not missing, f"{name}: every text has its translation" + "".join(f"\n         {texts[k]}: {k!r}" for k in missing[:20]))
    left = sorted(set(spanish) - set(texts))
    ok(not left, f"{name}: no translation is left over" + "".join(f"\n         {k!r}" for k in left[:20]))
every = [*es.items(), *es_panel.items(), *es_server.items()]
holes = [k for k, v in every if sorted(set(re.findall(r"\{\d+\}", k))) != sorted(set(re.findall(r"\{\d+\}", v)))]
ok(not holes, f"translations keep every value {holes[:5]}")
edges = [k for k, v in every if (k[:1] == " ", k[-1:] == " ") != (v[:1] == " ", v[-1:] == " ")]
ok(not edges, f"translations keep the spaces at the ends {edges[:5]}")
raw = [m[0] for m in re.finditer(r"(?:UI\.(?:tag|btn|note|toggle)|toast|confirm)\([\"`][^\"`]*[a-z][^\"`]*[\"`]", read("admin.js"))]
ok(not raw, f"admin.js: no visible text without T() {raw[:5]}")

sys.path.insert(0, ROOT)
from aimod import CATS  # noqa: E402
from settings import SPEC  # noqa: E402
from textutil import AGE_BUCKETS, ALL_CATEGORIES  # noqa: E402
written = {s[k]: f"settings.py {key}" for key, s in SPEC.items() for k in ("group", "label", "help") if s[k]}
written.update({label: "aimod.py" for _, label in CATS})
SERVER = {"settings.py": ("check", "_check_list", "consistency_problem", "password_problem"), "advisor.py": None, "admin.py": None,
          "hiderules.py": ("check", "try_add"), "aimod.py": ("check", "_post", "_complete", "classify"), "trackers.py": ("tracker_problem",),
          "scraper.py": None, "verify.py": ("_udp_tx", "_udp_session", "udp_scrape", "http_scrape", "check_tracker", "_recv_exact", "verify", "verdict")}
for f, functions in SERVER.items():
    for text, line in sentences(f, functions).items():
        written.setdefault(text, f"{f}:{line}")
# not shown to anybody, or translated piece by piece (the figures of the core table, the HTTP errors of the AI model)
for text in ("auto-tune undo", "admin panel", "changes: {setting: value} expected", "keys: list of setting names expected", "error: {0}: {1}",
             "action must be allow, hide, reset or reanalyse", "Bearer {0}", "Sexual Content or Sexual Acts.", "S12: Sexual Content.",
             "{0} Unsafe\nCategories:", "{0} core{1}{2}", " (this machine)", "{0} answered HTTP {1}{2} {3}", " (wrong or missing API key)",
             " (wrong API key, or blocked by the proxy)", " (method not allowed: check the endpoint URL)",
             " (this server has no {0}: with Ollama, IARemote or hosted APIs use the 'chat' model type)"):
    ok(written.pop(text, None) is not None, f"exception still in use: {text!r}")
missing = sorted(set(written) - set(es_server))
ok(not missing, f"the {len(written)} texts the server writes for the admin are translated" + "".join(f"\n         {written[k]}: {k!r}" for k in missing[:20]))
server = re.search(r"^const SERVER_ES = \{\n(.*?)^\};", read("i18n.js"), re.S | re.M)[1]
ok(all(json.dumps(x) + ":" in server for x in [*ALL_CATEGORIES, *(b[0] for b in AGE_BUCKETS)]), "categories and age ranges of the server are translated")
for f in ("index.html", "torrent.html"):
    src = read(f)
    ok(src.index("/static/i18n.js") < src.index("</head>") and 'id="lang"' in src, f"{f}: i18n.js in the head and the language selector")
    ok(src.index("/static/core.js") < src.index("/static/i18n-admin.js") < src.index("/static/admin.js"), f"{f}: the panel's Spanish just before admin.js")

print("\n" + ("ALL OK" if not FAILS else f"{len(FAILS)} FAILED"))
sys.exit(1 if FAILS else 0)
