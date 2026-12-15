"""Static checks of every module, without importing or running any of them (stdlib symtable + ast):

- every global name a function or the module body reads is defined, imported or a builtin (5.2.0 shipped a compact.py
  whose run_if_requested called a deleted function: a NameError at every start);
- `from <own module> import X` and `<own module>.attr` (read) name something that module defines.

Own modules = top-level *.py and pyengine/*.py; checked files = those plus tests/*.py.
"""
import ast
import builtins
import os
import symtable
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__spec__", "__loader__", "__package__", "__path__",
                                 "__builtins__", "__cached__", "__annotations__", "__dict__"}


def own_modules():
    """{module name: path} of the repository's importable modules."""
    out = {}
    for sub, prefix in (("", ""), ("pyengine", "pyengine.")):
        d = os.path.join(ROOT, sub)
        for f in sorted(os.listdir(d)):
            if f.endswith(".py"):
                out[prefix + f[:-3]] = os.path.join(d, f)
    return out


def checked_files(mods):
    t = os.path.join(ROOT, "tests")
    return sorted(mods.values()) + sorted(os.path.join(t, f) for f in os.listdir(t) if f.endswith(".py"))


def parse(path):
    src = open(path, encoding="utf-8").read()
    return src, ast.parse(src, path)


def module_names(src, tree, path):
    """Names bound at module level (anywhere in its body, conditional or not) + names functions declare global."""
    top = symtable.symtable(src, path, "exec")
    names = {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
    for n in ast.walk(tree):
        if isinstance(n, ast.Global):
            names.update(n.names)
    return top, names


def undefined_globals(src, tree, path):
    if any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names) for n in ast.walk(tree)):
        return []                                           # a star import binds names we cannot see
    top, bound = module_names(src, tree, path)
    out = []

    def walk(t):
        for s in t.get_symbols():
            n = s.get_name()
            if not s.is_referenced() or n in bound or n in BUILTINS:
                continue
            if t is top:
                if not (s.is_assigned() or s.is_imported() or s.is_namespace()):
                    out.append(f"{os.path.relpath(path, ROOT)}: module body reads undefined name {n}")
            elif s.is_global():
                out.append(f"{os.path.relpath(path, ROOT)}: {t.get_name()}() reads undefined global {n}")
        for c in t.get_children():
            walk(c)
    walk(top)
    return out


def bad_references(tree, path, mods, defined):
    """from <own module> import X / <own module>.attr where X / attr is not defined there."""
    out = []
    rel = os.path.relpath(path, ROOT)
    alias = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                if a.name in mods and (a.asname or "." not in a.name):     # "import pyengine.krpc" binds "pyengine"
                    alias[a.asname or a.name] = a.name
        elif isinstance(n, ast.ImportFrom):
            if n.level:                                     # relative: only inside pyengine/
                base = "pyengine" + ("." + n.module if n.module else "")
            else:
                base = n.module or ""
            for a in n.names:
                sub = base + "." + a.name
                if sub in mods:                             # "from pyengine import krpc": a module
                    alias[a.asname or a.name] = sub
                elif base in mods and a.name != "*" and a.name not in defined[base]:
                    out.append(f"{rel}:{n.lineno}: from {base} import {a.name}: not defined in {base}")
    for n in ast.walk(tree):
        if (isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load) and isinstance(n.value, ast.Name)
                and alias.get(n.value.id)):
            mod = alias[n.value.id]
            if n.attr not in defined[mod] and (mod + "." + n.attr) not in mods:
                out.append(f"{rel}:{n.lineno}: {n.value.id}.{n.attr}: not defined in {mod}")
    return out


def main():
    mods = own_modules()
    defined, problems = {}, []
    for name, path in mods.items():
        src, tree = parse(path)
        defined[name] = module_names(src, tree, path)[1]
    files = checked_files(mods)
    for path in files:
        src, tree = parse(path)
        problems += undefined_globals(src, tree, path)
        problems += bad_references(tree, path, mods, defined)
    assert not problems, "\n" + "\n".join(problems)
    print(f"{len(files)} files: every global name is defined, own-module imports and attributes exist: OK")

    # the check itself: it must catch what 5.2.0 shipped (a call to a function that is not there)
    src = "import os\n\ndef run(d):\n    if not requested(d):\n        return os.sep\n"
    tree = ast.parse(src)
    assert undefined_globals(src, tree, os.path.join(ROOT, "x.py")) == ["x.py: run() reads undefined global requested"]
    src = "x = 1\n\ndef f():\n    global y\n    y = x\n\ndef g():\n    return y + len([z for z in range(3)])\n"
    assert undefined_globals(src, ast.parse(src), os.path.join(ROOT, "x.py")) == []
    tree = ast.parse("import compact\nfrom trackers import NOPE\ncompact.nope()\ncompact.request\n")
    bad = bad_references(tree, os.path.join(ROOT, "x.py"), mods, defined)
    assert bad == ["x.py:2: from trackers import NOPE: not defined in trackers",
                   "x.py:3: compact.nope: not defined in compact"], bad
    print("the checker finds an undefined global, a missing import and a missing attribute: OK")
    print("test_static: all OK")


if __name__ == "__main__":
    sys.exit(main())
