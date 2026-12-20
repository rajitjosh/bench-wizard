"""Will the apps about to be added fit the apps a bench already has? Two checks, as Pilot makes them:

- the Frappe app versions each side declares (`[tool.bench.frappe-dependencies]` and
  `[tool.bench.optional-frappe-dependencies]`), checked in both directions against the versions on the bench;
- the PyPI packages: a pip dry run of the new apps' requirements, with every other app's requirements as
  constraints, so a package another app pinned cannot be moved without saying so.

Both only warn: they are shown on Review, and the person decides."""
import os
import re
import subprocess
import tempfile

from .deps import admits_version, read_pyproject, read_version, version_tuple

PIP_TIMEOUT = 180
_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _read(path):
    try:
        with open(path, errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def bench_apps(folder):
    """{app: {"version", "deps", "optional", "requirements"}} of the apps in the bench's apps/ folder."""
    apps_dir = os.path.join(folder, "apps")
    try:
        names = sorted(n for n in os.listdir(apps_dir) if os.path.isdir(os.path.join(apps_dir, n)))
    except OSError:
        return {}
    out = {}
    for name in names:
        project = read_pyproject(_read(os.path.join(apps_dir, name, "pyproject.toml")) or "")
        out[name] = {"version": read_version(_read(os.path.join(apps_dir, name, name, "__init__.py"))),
                     "deps": project["deps"], "optional": project["optional"],
                     "requirements": project["requirements"]}
    return out


def _fits(range_, version):
    """True, False, or None when either side is unknown."""
    numbers = version_tuple(version)
    if not range_ or not numbers:
        return None
    return admits_version(range_, numbers)


def version_problems(bench, new):
    """What does not fit, in words. `bench` is bench_apps(); `new` maps each app being added to its AppInfo."""
    problems = []
    for name, info in new.items():
        for kind, declared in (("needs", info.requires), ("works with", info.optional)):
            for other, range_ in declared.items():
                if other in new or other not in bench:
                    continue  # one being fetched is checked by its branch; one absent is not needed (optional)
                if _fits(range_, bench[other]["version"]) is False:
                    problems.append(f"{name} {kind} {other} {range_}, but this bench has {other} "
                                    f"{bench[other]['version']}")
        for other, app in bench.items():
            if other in new:
                continue
            for kind, declared in (("supports", app["deps"]), ("works with", app["optional"])):
                range_ = declared.get(name)
                if range_ and _fits(range_, info.version) is False:
                    problems.append(f"{other} on this bench {kind} {name} {range_}, but the branch picked is "
                                    f"{name} {info.version}")
    return problems


def _constraint(line):
    """A requirement usable as a pip constraint, or None: constraints may not carry extras or URLs."""
    line = line.strip()
    if not line or "[" in line.split(";")[0] or " @ " in line or "@" in line.split(";")[0].split("==")[0]:
        return None
    return line


def _owners(text, bench):
    """'  markdown~=3.5.1  # lms' lines for each package the resolver's message names that an app asked for."""
    named = {m.lower().replace("_", "-") for m in re.findall(r"[A-Za-z0-9][A-Za-z0-9._-]+", text)}
    lines = []
    for app, info in bench.items():
        for req in info["requirements"]:
            match = _NAME.match(req)
            if match and match.group(1).lower().replace("_", "-") in named:
                lines.append(f"  {req.strip()}  # {app}")
    return lines


def _conflict(output):
    """The part of pip's or uv's answer that says what clashes."""
    lines = [l.rstrip() for l in (output or "").splitlines() if l.strip()]
    start = next((i for i, l in enumerate(lines) if re.search(r"ERROR|×|No solution|conflict", l)), max(0, len(lines) - 12))
    keep = [l for l in lines[start:start + 14] if not l.startswith(("WARNING", "[notice]", "hint:"))]
    return "\n".join(keep)


def pip_problem(folder, new, bench, run=subprocess.run, timeout=PIP_TIMEOUT):
    """Why the new apps' PyPI requirements cannot join the bench's environment, or "" when they can.

    None when it could not be told (no pip or uv in reach, no network, too slow)."""
    wanted = [req for info in new.values() for req in info.requirements if req.strip()]
    if not wanted:
        return ""
    python = os.path.join(folder, "env", "bin", "python")
    if not os.path.exists(python):
        return None
    constraints = [c for app, info in bench.items() if app not in new for c in map(_constraint, info["requirements"]) if c]
    with tempfile.TemporaryDirectory(prefix="bench-wizard-pip-") as tmp:
        path = os.path.join(tmp, "constraints.txt")
        with open(path, "w") as fh:
            fh.write("\n".join(constraints) + "\n")
        tries = [[python, "-m", "pip", "install", "--dry-run", "--quiet", "--disable-pip-version-check",
                  "--no-input", "-c", path, *wanted],
                 ["uv", "pip", "install", "--dry-run", "--quiet", "--python", python, "-c", path, *wanted]]
        for argv in tries:
            try:
                result = run(argv, capture_output=True, text=True, errors="replace", timeout=timeout,
                             stdin=subprocess.DEVNULL, cwd=tmp)
            except (OSError, subprocess.TimeoutExpired):
                continue
            out = (result.stderr or "") + (result.stdout or "")
            if result.returncode == 0:
                return ""
            if re.search(r"No module named pip|no such option: --dry-run|unexpected argument", out):
                continue  # this pip cannot answer; try uv
            if re.search(r"conflict|No solution|ResolutionImpossible|Cannot install|unsatisfiable", out, re.I):
                owners = _owners(out, {a: i for a, i in bench.items() if a not in new})
                return _conflict(out) + ("\nAlready required by:\n" + "\n".join(owners) if owners else "")
            return None  # e.g. offline: says nothing about the apps
    return None


def check(folder, new, run=subprocess.run):
    """Review notices for adding the apps in `new` (app -> AppInfo) to the bench in `folder`."""
    if not new:
        return []
    bench = bench_apps(folder)
    notices = [f"Version check: {p}. Installing it anyway may break that app; pick a branch whose range fits."
               for p in version_problems(bench, new)]
    problem = pip_problem(folder, new, bench, run)
    if problem:
        notices.append(f"PyPI check: {', '.join(new)} need{'s' if len(new) == 1 else ''} packages at versions another "
                       f"app on this bench rules out, so installing would replace a package that app relies on.\n"
                       f"{problem}\nWiden the requirement in the stricter app's pyproject.toml, update the app that "
                       "pinned it, or use another bench.")
    elif problem is None:
        notices.append("PyPI check skipped: neither the bench's pip nor uv could answer (offline, or an old pip). "
                       "Package versions were not compared with the other apps.")
    return notices
