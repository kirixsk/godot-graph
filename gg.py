#!/usr/bin/env python3
"""godot-graph: graphify for C# Godot projects, with scenes, resources and shaders included.

usage: gg.py [--root DIR] COMMAND [ARGS]

Every lookup refreshes the graph first when project files changed.

  find TEXT           nodes whose name contains TEXT (ids, display names, files, symbols)
  check               list content ids and res:// paths that point nowhere (exit 1 if any)
  refresh [--force]   bring the graph up to date (--force: even if nothing changed)
  COMMAND             any graphify lookup: explain, affected, path, def, callers, callees,
                      chain, importers, tests, outline, query, god-nodes, cycles
"""
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEPS = HERE / ".deps"
GRAPHIFY = "graphifyy==0.9.132"  # the overlay relies on this version's graph.json shape
OUT = ".godot-graph"
RULES = ".godot-graph.json"
LOOKUPS = {"explain", "affected", "path", "def", "callers", "callees", "chain", "importers",
           "tests", "outline", "query", "god-nodes", "cycles"}
# Files graphify itself does not index. A change here only needs the (fast) overlay step.
OVERLAY_ONLY = {".tres", ".tscn", ".gdshader", ".gdshaderinc", ".godot", ".csv", ".import", ".uid",
                ".translation", ".png", ".svg", ".jpg", ".webp", ".wav", ".ogg", ".mp3", ".ttf", ".otf"}


def log(msg):
    print(f"[godot-graph] {msg}", file=sys.stderr)


def env():
    # PYTHONUTF8: Windows would otherwise read and print text in a legacy code page.
    return {**os.environ, "PYTHONPATH": str(DEPS), "GRAPHIFY_OUT": f"{OUT}/graphify-out", "PYTHONUTF8": "1"}


def bootstrap():
    """Install the pinned graphify into .deps (no venv or system pip needed)."""
    stamp = DEPS / "installed.txt"
    want = f"{GRAPHIFY} py{sys.version_info[0]}.{sys.version_info[1]}"
    if stamp.exists() and stamp.read_text() == want:
        return
    with locked(HERE / ".deps.lock"):
        if not (stamp.exists() and stamp.read_text() == want):
            install(stamp, want)


def install(stamp, want):
    log(f"installing {GRAPHIFY} into {DEPS} (first run only)")
    tmp = HERE / ".deps.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    with urllib.request.urlopen("https://pypi.org/pypi/pip/json", timeout=30) as r:
        wheel = next(u for u in json.load(r)["urls"] if u["packagetype"] == "bdist_wheel")
    with urllib.request.urlopen(wheel["url"], timeout=60) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != wheel["digests"]["sha256"]:
        sys.exit("pip download is corrupt; try again")
    pip = tmp / wheel["filename"]
    pip.write_bytes(data)
    subprocess.run([sys.executable, str(pip / "pip"), "install", "-q", "--target", str(tmp / "site"), GRAPHIFY],
                   check=True, stdout=sys.stderr)
    shutil.rmtree(DEPS, ignore_errors=True)
    (tmp / "site").rename(DEPS)
    stamp.write_text(want)
    shutil.rmtree(tmp)


def project_files(root):
    """Project files relative to root, honouring .gitignore when there is a git repo."""
    r = subprocess.run(["git", "-C", str(root), "ls-files", "-coz", "--exclude-standard"], capture_output=True)
    if r.returncode == 0:
        names = {n for n in r.stdout.decode("utf-8", "surrogateescape").split("\0") if n}
    else:
        names = set()
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if not x.startswith(".") and x not in ("bin", "obj")]
            names.update((Path(d) / f).relative_to(root).as_posix() for f in files)
    return sorted(n for n in names if not n.startswith(OUT + "/"))


def fingerprint(root, files):
    code, overlay = hashlib.sha256(GRAPHIFY.encode()), hashlib.sha256()
    for f in (HERE / "overlay.py", HERE / "gg.py"):
        overlay.update(f.read_bytes())
    for f in files:
        try:
            st = (root / f).stat()
        except OSError:
            continue  # tracked but deleted: its absence changes the hash
        h = overlay if Path(f).suffix.lower() in OVERLAY_ONLY or f == RULES else code
        h.update(f"{f}\0{st.st_size}\0{st.st_mtime_ns}\n".encode("utf-8", "surrogateescape"))
    return {"code": code.hexdigest(), "overlay": overlay.hexdigest()}


@contextlib.contextmanager
def locked(path):
    with open(path, "a+") as f:
        if os.name == "nt":
            import msvcrt
            while True:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    pass
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def locate(start):
    """The folder to index and the Godot project's path inside it ("" when they are the same folder).

    They differ only if the folder's .godot-graph.json names the project: {"project": "src"}."""
    folders = (start, *start.parents)
    game = next((d for d in folders if (d / "project.godot").exists()), None)
    for d in folders:
        try:
            sub = json.loads((d / RULES).read_text("utf-8")).get("project")
        except (OSError, ValueError, AttributeError):
            continue
        if not sub:
            continue
        project = (d / sub).resolve()
        if game not in (None, project):
            continue  # this lookup is about another game
        if not (project / "project.godot").exists() or not project.is_relative_to(d):
            sys.exit(f'{d / RULES}: "project" must be a folder inside {d} that holds project.godot, not "{sub}"')
        return d, "" if project == d else project.relative_to(d).as_posix()
    if game is None:
        sys.exit(f'no project.godot here or above; use --root DIR, or name its folder as "project" in {RULES}')
    return game, ""


def refresh(root, project="", force=False):
    out = root / OUT
    out.mkdir(exist_ok=True)
    state_file, graph = out / "state.json", out / "graph.json"
    base = out / "graphify-out" / "graph.json"
    with locked(out / "lock"):
        try:
            old = json.loads(state_file.read_text())
        except (OSError, ValueError):
            old = {}
        # Taken before building, so an edit made during the build triggers another refresh.
        files = project_files(root)
        new = fingerprint(root, files)
        if new == old and graph.exists() and not force:
            return False
        t = time.time()
        if force or new["code"] != old.get("code") or not base.exists():
            # Always --force: a plain update loses calls from unchanged files into a moved one.
            # Parsed files stay cached, so this matches a clean build at a fraction of the time.
            cmd = [sys.executable, "-m", "graphify", "update", ".", "--no-cluster", "--force"]
            r = subprocess.run(cmd, cwd=root, env=env(), capture_output=True, encoding="utf-8", errors="replace")
            if r.returncode or not base.exists():
                sys.exit(f"graphify update failed:\n{r.stdout}\n{r.stderr}")
        r = subprocess.run([sys.executable, str(HERE / "overlay.py"), str(root), str(base), str(graph), project],
                           input="\0".join(files).encode("utf-8", "surrogateescape"), env=env(), capture_output=True)
        if r.returncode:
            sys.exit(f"overlay failed:\n{r.stderr.decode('utf-8', 'replace')}")
        state_file.write_text(json.dumps(new))
        log(f"graph refreshed in {time.time() - t:.1f}s")
        return True


def find(graph, text, limit=40):
    words = text.lower().split()
    hits = []
    for n in json.loads(graph.read_text("utf-8"))["nodes"]:
        label = n.get("label", "")
        if n.get("source_file") and all(w in label.lower() for w in words):
            hits.append((len(label), label, f'{n["source_file"]}:{(n.get("source_location") or "L1")[1:]}'))
    hits.sort()
    for _, label, where in hits[:limit]:
        print(f"{label}  {where}")
    if len(hits) > limit:
        print(f"... {len(hits) - limit} more; narrow the text")
    if not hits:
        print(f"nothing named '{text}'")
    return 0 if hits else 4


def exact_names(graph, cmd, args):
    """Point class names, content ids and display names at one node: graphify calls 'Game' ambiguous
    when Game.cs holds it, and a content id is often a sprite name too."""
    if cmd not in ("explain", "affected", "path"):
        return [args]
    ids = json.loads(graph.with_name("ids.json").read_text("utf-8"))
    runs = [[]]
    for a in args:
        runs = [r + [f] for r in runs for f in ids.get(a) or ids.get(a.lower(), [a])]
    return runs


def main(argv):
    if not (3, 11, 5) <= sys.version_info[:3] < (3, 15):
        sys.exit(f"godot-graph needs Python 3.11.5 to 3.14, this is {sys.version.split()[0]}")
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    root = Path.cwd()
    if argv[:1] == ["--root"] and len(argv) > 1:
        root, argv = Path(argv[1]), argv[2:]
    root, project = locate(root.resolve())
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd, args = argv[0], argv[1:]
    if cmd not in LOOKUPS | {"find", "check", "refresh"}:
        sys.exit(f"unknown command '{cmd}'\n{__doc__}")
    bootstrap()
    changed = refresh(root, project, force=cmd == "refresh" and "--force" in args)
    graph = root / OUT / "graph.json"
    if cmd == "refresh":
        if not changed:
            log("already up to date")
        return 0
    if cmd == "find":
        return find(graph, " ".join(args))
    if cmd == "check":
        problems = json.loads((root / OUT / "problems.json").read_text("utf-8"))
        print("\n".join(problems) or "all content ids and res:// paths resolve")
        return 1 if problems else 0
    codes = [subprocess.run([sys.executable, "-m", "graphify", cmd, *run, "--graph", str(graph)],
                            cwd=root, env=env()).returncode for run in exact_names(graph, cmd, args)]
    return min(codes)  # an id shared by several resources succeeds if one of them has an answer


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
