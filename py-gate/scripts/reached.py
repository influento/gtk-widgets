"""The test files that a change reaches, for --local: pytest's equal of vitest's --changed.

usage: <changed paths, one per line> | uv run python py-gate/scripts/reached.py
       prints each test file (conf.py test-files) that imports a changed module, directly or through other
       modules of the project; nothing when none does. Exit 3: the change cannot be followed, and every test
       runs. gate.sh itself runs every test for a config file and before the first commit.

A static import graph of the .py files git sees (tracked, or untracked and not ignored) that no exclude glob
covers, read from the source alone: the same files give the same answer, with no record of an earlier run.
- `import a.b.c` runs `a/__init__.py` and `a/b/__init__.py` first: a module imports its parent packages.
- `from a.b import c` imports `a.b`, and `a.b.c` when that is a module. An import inside a function counts.
- An import held in a string (`"from a.b import c"`, a `python -c` program) and a quoted dotted name that is a
  module (`importlib.import_module("a.b")`) count, read from the text: a comment that names a module only
  adds a test.
- A module under src/ is named from there; any other file from the project root (tests/helpers.py is
  tests.helpers) and by each shorter suffix (helpers), since pytest can put a test's folder on sys.path.
- A conftest.py that the change reaches runs every test file under its folder.
- A changed test file runs itself. A changed .pyi reaches nothing: Python never imports a stub.
- Any other file (test data, a .ui or .css file) reaches nothing, as in vitest; the full run runs every test.
A file that does not parse, or any other error: exit 3.
"""

import ast
import fnmatch
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conf import exclude, test_files  # py-gate/conf.py, beside scripts/

ALL = 3
NAME = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*"
IN_STRING = re.compile(rf"""(?:^|[\s;"'])(?:import\s+({NAME})|from\s+({NAME})\s+import\s+\(?\s*([\w, \t]+))""")
QUOTED = re.compile(r"""["']([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)["']""")


def names(path: str) -> list[str]:
    """The dotted names a .py file is imported by, its own first."""
    parts = list(Path(path).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    if parts[:1] == ["src"]:
        return [".".join(parts[1:])] if len(parts) > 1 else []
    return [".".join(parts[i:]) for i in range(len(parts))]


def project_files(globs: list[str]) -> list[str]:
    """The .py files git sees under the current folder that exist and that no glob excludes; py-gate's own are
    config, which runs every test."""
    out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "."],
                         capture_output=True, check=True).stdout.decode("utf-8", "surrogateescape")
    return sorted({p for p in out.split("\0") if p.endswith(".py") and not p.startswith("py-gate/") and Path(p).is_file()
                   and not any(fnmatch.fnmatch(p, g) for g in globs)})


def statements(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Every statement, nested ones too. Expressions are not walked: they hold no import statement, and walking
    them took most of the time."""
    for node in body:
        yield node
        for _, value in ast.iter_fields(node):
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, ast.stmt):
                        yield from statements([item])
                    elif isinstance(item, (ast.excepthandler, ast.match_case)):
                        yield from statements(item.body)


def imported(path: str, module: str, source: str) -> set[str]:
    """Every dotted name the file may import, a module of the project or not."""
    out: set[str] = set()
    for node in statements(ast.parse(source, filename=path).body):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                pkg = module.split(".") if Path(path).name == "__init__.py" else module.split(".")[:-1]
                pkg = pkg[: max(len(pkg) - node.level + 1, 0)]
                base = ".".join([*pkg, *([base] if base else [])])
            if base:
                out.add(base)
            out.update(f"{base}.{a.name}" if base else a.name for a in node.names if a.name != "*")
    for plain, base, what in IN_STRING.findall(source):
        out.update([plain] if plain else [base, *(f"{base}.{n.strip()}" for n in what.split(",") if n.strip())])
    out.update(QUOTED.findall(source))
    return out


def resolve(name: str, modules: dict[str, set[str]]) -> set[str]:
    """The files of the longest prefix of the name that is a module of the project; none for another package."""
    parts = name.split(".")
    while parts:
        found = modules.get(".".join(parts))
        if found:
            return found
        parts.pop()
    return set()


def reached(changed: list[str]) -> list[str]:
    files = project_files(exclude(Path()))
    modules: dict[str, set[str]] = defaultdict(set)
    # A deleted module keeps its name: what imports it breaks.
    for path in {*files, *(c for c in changed if c.endswith(".py"))}:
        for n in names(path):
            modules[n].add(path)
    importers: dict[str, set[str]] = defaultdict(set)
    for path in files:
        own = names(path)
        module = own[0] if own else ""
        source = Path(path).read_text(encoding="utf-8", errors="surrogateescape")
        deps = {d for n in imported(path, module, source) for d in resolve(n, modules)}
        parts = module.split(".")
        deps.update(d for i in range(1, len(parts)) for d in resolve(".".join(parts[:i]), modules))
        for d in deps - {path}:
            importers[d].add(path)
    seen = {c for c in changed if c.endswith(".py")}
    todo = list(seen)
    while todo:
        for f in importers.get(todo.pop(), set()) - seen:
            seen.add(f)
            todo.append(f)
    folders = [Path(f).parent.as_posix() for f in seen if Path(f).name == "conftest.py"]
    return [t for t in test_files(Path()) if t in seen or any(d == "." or t.startswith(d + "/") for d in folders)]


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="surrogateescape")
    try:
        found = reached(sorted({line for line in sys.stdin.read().split("\n") if line}))
    except Exception:  # a file that does not parse, no git: every test runs, and ruff names a syntax error
        sys.exit(ALL)
    for t in found:
        print(t)
