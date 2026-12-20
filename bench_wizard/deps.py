"""Read what a Frappe app requires from its repository, and resolve a selection."""
import ast
import json
import os
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .gitauth import scrub
from .graph import CycleError, toposort


@dataclass
class AppInfo:
    app_name: str
    app_title: str
    app_description: str
    requires_python: str
    requires: dict  # required app -> version range, "" when unknown
    requires_node: int = 0  # lowest Node major its package.json files accept, 0 when unstated
    doctypes: frozenset = frozenset()  # its own DocTypes, as their folder names ("sales_invoice")
    uses: list = field(default_factory=list)  # (kind, target, why): what it builds on without declaring it
    scanned: bool = True  # False when its files could not be read in time, so `uses` may be missing some
    version: str = ""  # its __version__, "" when unknown
    optional: dict = field(default_factory=dict)  # app -> range: apps it works with but does not need
    requirements: list = field(default_factory=list)  # its PyPI requirements ([project] dependencies)


@dataclass
class Resolution:
    order: list = field(default_factory=list)
    apps: dict = field(default_factory=dict)
    notices: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    suggest: list = field(default_factory=list)  # {app, title, why}: catalog apps an app builds on, not picked
    infos: dict = field(default_factory=dict)  # app -> AppInfo of the apps that could be read
    node: str = ""  # Node major for the bench: the version's, raised to what the apps need


class InspectError(RuntimeError):
    pass


class NotAFrappeApp(InspectError):
    pass


_SECTION = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_PAIR = re.compile(r"""^\s*([A-Za-z0-9_.-]+|"[^"]+")\s*=\s*(["'])(.*?)\2\s*(?:#.*)?$""")


def read_array(text, section, key):
    """The strings of a TOML array `key = [...]` in `[section]`, comments and all; [] when there is none.

    A string may hold brackets ("pkg[extra]>=1"), so the array ends at the first "]" outside a string."""
    lines, inside, found = text.splitlines(), "", None
    for i, line in enumerate(lines):
        header = _SECTION.match(line)
        if header:
            inside = header.group(1).strip()
            continue
        if inside == section and re.match(rf"\s*{re.escape(key)}\s*=\s*\[", line):
            found = "\n".join(lines[i:]).split("[", 1)[1]
            break
    if found is None:
        return []
    out, i = [], 0
    while i < len(found):
        ch = found[i]
        if ch == "]":
            break
        if ch == "#":
            i = found.find("\n", i) if "\n" in found[i:] else len(found)
            continue
        if ch in "\"'":
            end = found.find(ch, i + 1)
            if end < 0:
                break
            out.append(found[i + 1:end])
            i = end
        i += 1
    return out


def read_pyproject(text):
    """Read the few values we need. Python 3.10 has no tomllib."""
    out = {"name": "", "requires_python": "", "deps": {}, "optional": {},
           "requirements": read_array(text, "project", "dependencies")}
    section = ""
    for line in text.splitlines():
        header = _SECTION.match(line)
        if header:
            section = header.group(1).strip()
            continue
        pair = _PAIR.match(line)
        if not pair:
            continue
        key, value = pair.group(1).strip('"'), pair.group(3)
        if section == "project" and key == "name":
            out["name"] = value
        elif section == "project" and key == "requires-python":
            out["requires_python"] = value
        elif section == "tool.bench.frappe-dependencies":
            out["deps"][key] = value
        elif section == "tool.bench.optional-frappe-dependencies":
            out["optional"][key] = value
    return out


_VERSION = re.compile(r"""^__version__\s*=\s*["']([^"']+)["']""", re.M)


def read_version(text):
    """The version an app's __init__.py states ("15.40.2"); "" when it states none."""
    match = _VERSION.search(text or "")
    return match.group(1) if match else ""


def version_tuple(version):
    """(15, 40, 2) for "15.40.2"; a pre-release tail such as "-dev" or "b1" is dropped."""
    parts = []
    for part in str(version or "").split("."):
        match = re.match(r"\d+", part)
        if not match:
            break
        parts.append(int(match.group()))
        if match.group() != part:
            break
    return tuple(parts)


def read_hooks(text):
    """Read literal assignments from hooks.py without executing it."""
    out = {"app_name": "", "app_title": "", "app_description": "", "required_apps": []}
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return out
    for node in tree.body:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id in out):
            continue
        try:
            value = ast.literal_eval(node.value)
        except ValueError:
            continue
        name = node.targets[0].id
        if name == "required_apps":
            if isinstance(value, (list, tuple)):
                out[name] = [str(v).rsplit("/", 1)[-1] for v in value]
        elif isinstance(value, str):
            out[name] = value
    return out


# hooks.py dicts keyed by the DocTypes an app customizes, with what that means, for the Review screen
DOCTYPE_HOOKS = {
    "override_doctype_class": "overrides the {} class", "extend_doctype_class": "extends the {} class",
    "doc_events": "hooks into {} events", "doctype_js": "adds a form script to {}",
    "doctype_list_js": "adds a list script to {}", "doctype_tree_js": "adds a tree script to {}",
    "permission_query_conditions": "filters who sees {}", "has_permission": "checks permissions on {}",
    "override_doctype_dashboards": "changes the {} dashboard", "standard_queries": "replaces the {} search",
}
# The field of a fixture record that names the DocType it customizes (Custom Field, Property Setter,
# Client Script, Workflow, Print Format, Report...)
FIXTURE_TARGETS = ("dt", "doc_type", "document_type", "ref_doctype", "reference_doctype")
DOCTYPE_JSON = re.compile(r"(?:^|/)doctype/([^/]+)/\1\.json$")
IMPORT = re.compile(r"^\s*(?:from|import)\s+([A-Za-z_]\w*)", re.M)
DOTTED = re.compile(r"([a-z_][a-z0-9_]*)\.[A-Za-z_][\w.]*")
SCAN_PY_LIMIT = 400  # an app with more .py files than this (ERPNext, HRMS) is not scanned for imports


def doctype_folder(name):
    """The folder Frappe keeps a DocType in: frappe.scrub of its name."""
    return name.replace(" ", "_").replace("-", "_").lower()


def read_customizations(text):
    """(kind, target, why) for what hooks.py builds on: ("doctype", "Sales Invoice", "overrides the Sales
    Invoice class"), and ("module", "erpnext", ...) for each dotted path into a module, e.g. an override of
    "erpnext.x.y"."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    uses = []
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in DOCTYPE_HOOKS and isinstance(node.value, ast.Dict)):
            for key in node.value.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value != "*":
                    uses.append(("doctype", key.value, DOCTYPE_HOOKS[node.targets[0].id].format(key.value)))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and DOTTED.fullmatch(node.value):
            uses.append(("module", node.value.split(".", 1)[0], f"names {node.value} in hooks.py"))
    return uses


def read_fixture_uses(path, text):
    """("doctype", target, why) for each fixture record that customizes another DocType."""
    try:
        records = json.loads(text)
    except ValueError:
        return []
    uses = []
    for record in records if isinstance(records, list) else []:
        target = next((record[k] for k in FIXTURE_TARGETS if isinstance(record, dict)
                       and isinstance(record.get(k), str) and record[k]), None)
        if target:
            uses.append(("doctype", target, f"adds {record.get('doctype') or 'a record'} to {target} "
                                            f"({path.split('/', 1)[-1]})"))
    return uses


def read_imports(path, text):
    """("module", top-level module, why) for each module a .py file imports."""
    return [("module", module, f"imports {module} in {path}") for module in IMPORT.findall(text)]


_CLAUSE = re.compile(r"^(>=|<=|==|~=|!=|>|<)\s*(\d+(?:\.\d+)*)")


def _clauses(range_):
    for part in (range_ or "").split(","):
        match = _CLAUSE.match(part.strip())
        if match:
            yield match.group(1), tuple(int(n) for n in match.group(2).split("."))


def admits_major(range_, major):
    """True if some release with this major version can satisfy the range."""
    for op, version in _clauses(range_):
        first, rest = version[0], any(version[1:])
        if op in (">=", ">") and major < first:
            return False
        if op == "<" and not (major < first or (major == first and rest)):
            return False
        if op == "<=" and major > first:
            return False
        if op in ("==", "~=") and major != first:
            return False
    return True


def admits_version(range_, version):
    for op, bound in _clauses(range_):
        exact = version[:len(bound)]
        width = max(len(version), len(bound))
        version = tuple(version) + (0,) * (width - len(version))
        bound_padded = bound + (0,) * (width - len(bound))
        if op == ">=" and not version >= bound_padded:
            return False
        if op == ">" and not version > bound_padded:
            return False
        if op == "<" and not version < bound_padded:
            return False
        if op == "<=" and not version <= bound_padded:
            return False
        if op == "==" and exact != bound:
            return False
        if op == "~=" and not (version >= bound_padded and exact[:-1] == bound[:-1]):
            return False
    return True


def supported_majors(range_):
    return [major for major in range(10, 31) if admits_major(range_, major)]


def node_floor(range_):
    """The lowest Node major an engines.node range accepts, e.g. ">=22.12.0" -> 22; 0 when unknown."""
    # shortcut: takes each "||" alternative's first number as its floor; misreads "<20" alone as 20.
    floors = [int(m.group()) for alt in str(range_ or "").split("||") if (m := re.search(r"\d+", alt))]
    return min(floors, default=0)


def read_node_floor(text):
    try:
        engines = json.loads(text).get("engines") or {}
    except (ValueError, AttributeError):
        return 0
    return node_floor(engines.get("node")) if isinstance(engines, dict) else 0


def _git(args, cwd=None, timeout=120, env=None):
    env = dict(os.environ, **(env or {}), GIT_TERMINAL_PROMPT="0")
    # Not from the wizard's own folder (start.sh runs it there): a clone's local credential or config settings
    # would answer for every repository, instead of the login the person uses everywhere else.
    cwd = cwd or tempfile.gettempdir()
    try:
        return subprocess.run(["git", *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise InspectError(f"git {next(a for a in args if not a.startswith('-'))} timed out") from exc
    except OSError as exc:
        raise InspectError(f"cannot run git: {exc}") from exc


def _show(repo_dir, path, env=None):
    result = _git(["show", f"HEAD:{path}"], cwd=repo_dir, env=env)
    return result.stdout if result.returncode == 0 else None


def _read_files(clone, paths, env=None):
    """{path: text} of many files of a blobless clone: one checkout fetches every missing blob in one request,
    where `git show` per file would fetch them one by one."""
    listing = os.path.join(os.path.dirname(clone), "paths.txt")
    with open(listing, "w") as fh:
        fh.write("\n".join(paths) + "\n")
    try:
        _git(["--literal-pathspecs", "checkout", "HEAD", f"--pathspec-from-file={listing}"], cwd=clone, env=env)
    except InspectError:
        return None  # the scan only refines install order: a slow fetch of hundreds of files must not fail
    out = {}
    for path in paths:
        try:
            with open(os.path.join(clone, path), errors="replace") as fh:
                out[path] = fh.read()
        except OSError:
            pass
    return out


def inspect(repo, branch, env=None, scan=True):
    """Read pyproject.toml and hooks.py from a repo without checking it out.

    `branch` may be a branch or a tag. `env` carries Git credentials, if any. `scan` also reads its fixtures and
    Python files for what it uses without declaring it: slow on a big app, and only install order needs it.
    """
    with tempfile.TemporaryDirectory(prefix="bench-wizard-") as tmp:
        clone = os.path.join(tmp, "r")
        result = _git(["clone", "--quiet", "--depth", "1", "--filter=blob:none", "--no-checkout",
                       "--branch", branch, repo, clone], env=env)
        if result.returncode != 0:
            lines = [l for l in result.stderr.strip().splitlines() if not l.startswith("warning:")]
            raise InspectError(scrub(lines[-1]) if lines else "git clone failed")
        files = _git(["ls-tree", "-r", "--name-only", "HEAD"], cwd=clone, env=env).stdout.splitlines()
        hooks_dirs = [f.split("/")[0] for f in files if re.fullmatch(r"[^/]+/hooks\.py", f)]

        project = {"name": "", "requires_python": "", "deps": {}, "optional": {}, "requirements": []}
        if "pyproject.toml" in files:
            project = read_pyproject(_show(clone, "pyproject.toml", env) or "")
        if not hooks_dirs and not project["name"]:
            raise NotAFrappeApp("not a Frappe app: no pyproject.toml or hooks.py found")

        folder = ""
        for candidate in (project["name"], project["name"].replace("-", "_")):
            if candidate in hooks_dirs:
                folder = candidate
                break
        if not folder and len(hooks_dirs) == 1:
            folder = hooks_dirs[0]
        hooks_text = (_show(clone, f"{folder}/hooks.py", env) or "") if folder else ""
        version = read_version(_show(clone, f"{folder}/__init__.py", env)) if folder else ""
        hooks = read_hooks(hooks_text)
        # Nested frontends (e.g. chat/frontend) can need a newer Node than the root package.json says.
        packages = [f for f in files if f.rsplit("/", 1)[-1] == "package.json" and "node_modules/" not in f]
        node = max((read_node_floor(_show(clone, f, env) or "") for f in packages), default=0)

        # What it builds on without declaring it: other apps' DocTypes it customizes, and modules it uses
        uses = read_customizations(hooks_text)
        fixtures = [f for f in files if folder and f.startswith(f"{folder}/fixtures/") and f.endswith(".json")]
        py = [f for f in files if f.endswith(".py")]
        wanted = fixtures + (py if len(py) <= SCAN_PY_LIMIT else []) if scan else []
        read = _read_files(clone, wanted, env) if wanted else {}
        for path, text in (read or {}).items():
            uses += read_fixture_uses(path, text) if path.endswith(".json") else read_imports(path, text)
        doctypes = frozenset(m.group(1) for f in files if (m := DOCTYPE_JSON.search(f)))

    name = hooks["app_name"] or folder or project["name"].replace("-", "_")
    requires = dict(project["deps"])
    for required in hooks["required_apps"]:
        requires.setdefault(required, "")
    requires.pop(name, None)
    first = {}  # one reason per target: an app adds dozens of custom fields to one DocType
    for kind, target, why in uses:
        first.setdefault((kind, target), why)
    return AppInfo(name, hooks["app_title"] or name, hooks["app_description"],
                   project["requires_python"], requires, node, doctypes,
                   [(kind, target, why) for (kind, target), why in first.items()], read is not None,
                   version, dict(project["optional"]), list(project["requirements"]))


def _branch_major(branch):
    """The major version a ref names: `version-15` or a tag such as `v15.115.0`."""
    match = re.fullmatch(r"version-(\d+)|v(\d+)\.\d+.*", branch or "")
    return int(match.group(1) or match.group(2)) if match else None


def _names(names):
    return ", ".join(sorted(names)) or "nothing"


def resolve(selected, catalog, version, inspect_fn=inspect, present=()):
    """Follow each selected app's declared requirements and work out the install order.

    `selected` maps app name to {"repo", "branch", "title", "added_for"}; frappe is implied.
    `present` names apps the bench already has, which satisfy a requirement without being fetched.
    """
    res = Resolution(apps={name: dict(app) for name, app in selected.items() if name != "frappe"})
    profile = catalog["frappe_versions"][version]
    version_major = _branch_major(version)
    python = tuple(int(n) for n in profile["python"].split("."))
    graph, infos = {}, {}

    def safe_inspect(name):
        app = res.apps[name]
        try:
            return inspect_fn(app["repo"], app["branch"])
        except InspectError as exc:
            return exc

    wave = list(res.apps)
    while wave:
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(safe_inspect, wave))
        next_wave = []
        for name, info in zip(wave, results):
            app = res.apps[name]
            title = app["title"]
            listed = set(catalog["apps"].get(name, {}).get("requires", [])) - {"frappe"}
            if isinstance(info, Exception):
                res.errors.append(f"{title}: could not read its requirements ({info})")
                graph[name] = listed
                continue
            infos[name] = info
            declared = set(info.requires) - {"frappe", name}
            if name in catalog["apps"] and declared != listed:
                res.notices.append(f"{title}: the catalog lists {_names(listed)} as required, "
                                   f"but the app declares {_names(declared)}. Both are used.")
            graph[name] = declared | listed

            frappe_range = info.requires.get("frappe", "")
            if version_major is not None and not admits_major(frappe_range, version_major):
                majors = ", ".join(str(m) for m in supported_majors(frappe_range)) or frappe_range
                res.errors.append(f"{title} branch {app['branch']} supports Frappe {majors}, "
                                  f"not {version_major}")
            if not admits_version(info.requires_python, python):
                res.errors.append(f"{title} branch {app['branch']} needs Python {info.requires_python}, "
                                  f"but {profile['title']} uses Python {profile['python']}")

            for required in sorted(graph[name]):
                if required in res.apps or required in present:
                    continue
                known = catalog["apps"].get(required)
                if known is None:
                    res.errors.append(f"{title} needs {required}, which is not in the catalog; "
                                      f"add it as a custom app")
                elif version not in known["branches"]:
                    res.errors.append(f"{title} needs {known['title']}, which is not available "
                                      f"for {profile['title']}")
                else:
                    res.apps[required] = {"repo": known["repo"], "branch": known["branches"][version],
                                          "title": known["title"], "added_for": title}
                    next_wave.append(required)
        wave = next_wave

    for name, info in infos.items():
        for required, range_ in info.requires.items():
            if required == "frappe" or required not in res.apps:
                continue
            major = _branch_major(res.apps[required]["branch"])
            if major is not None and not admits_major(range_, major):
                res.errors.append(
                    f"{res.apps[name]['title']} branch {res.apps[name]['branch']} needs "
                    f"{res.apps[required]['title']} {range_}, but branch "
                    f"{res.apps[required]['branch']} is selected")

    res.node = profile["node"]
    needs = {res.apps[n]["title"]: i.requires_node for n, i in infos.items()
             if i.requires_node > int(profile["node"])}
    if needs:
        res.node = str(max(needs.values()))
        why = ", ".join(f"{title} needs Node {major} or newer" for title, major in sorted(needs.items()))
        res.notices.append(f"{why}. The bench uses Node {res.node} instead of {profile['node']}.")

    res.infos = infos
    names = list(res.apps)  # the order the apps were given in decides ties
    try:
        res.order = toposort(names, graph)
    except CycleError as exc:
        res.errors.append(str(exc))
        res.order = names
        return res
    _infer_order(res, graph, infos, catalog, version, present)
    return res


def _infer_order(res, graph, infos, catalog, version, present):
    """Put each app after the apps whose DocTypes it customizes or whose code it uses, though it does not declare
    them: its fixtures and overrides need them installed first. What the apps declare wins any conflict."""
    owner = {doctype: name for name, info in infos.items() for doctype in info.doctypes}
    titles = {name: app["title"] for name, app in res.apps.items()}
    names, refused = list(res.apps), set()
    for name, info in infos.items():
        title = titles[name]
        if not info.scanned:
            res.notices.append(f"{title}: its files could not be read in time, so its install order follows only "
                               "the apps it declares. Press Re-run checks to try again.")
        for kind, target, why in info.uses:
            other = owner.get(doctype_folder(target)) if kind == "doctype" else target
            if other in (None, name, "frappe") or other in graph[name] or other in present or (name, other) in refused:
                continue
            if other in res.apps:
                trial = dict(graph, **{name: graph[name] | {other}})
                try:
                    res.order = toposort(names, trial)
                except CycleError:
                    refused.add((name, other))
                    res.notices.append(f"{title} {why}, so it would go after {titles[other]}, but {titles[other]} "
                                       f"has to go after {title} by what the apps declare; that order is kept.")
                    continue
                graph = trial
                res.apps[name].setdefault("after", []).append(f"{title} after {titles[other]}: it {why}")
            elif kind == "module" and other in catalog["apps"] and all(s["app"] != other for s in res.suggest):
                known = catalog["apps"][other]
                if version in known["branches"]:
                    res.suggest.append({"app": other, "title": known["title"], "why": f"{title} {why}"})
                else:
                    res.notices.append(f"{title} {why}, but {known['title']} is not available for this version.")
