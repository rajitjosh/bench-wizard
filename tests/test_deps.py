import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from bench_wizard import deps

PYPROJECT = '''[project]
name = "lending"
requires-python = ">=3.10"
dependencies = [
    "numpy",  # not a frappe dependency
]

[tool.bench.frappe-dependencies]
# comment line
frappe = ">=15.0.0,<16.0.0"
erpnext = '>=15.0.0,<16.0.0'  # trailing comment

[tool.bench.dev-dependencies]
ignored = "1.0"
'''


def make_repo(root, name, files, branch="version-15"):
    repo = Path(root) / name
    repo.mkdir()
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    run = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)
    run("init", "-q", "-b", branch)
    run("add", ".")
    run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    return str(repo)


class ReadPyprojectTest(unittest.TestCase):
    def test_reads_name_python_and_frappe_dependencies(self):
        got = deps.read_pyproject(PYPROJECT)
        self.assertEqual(got["name"], "lending")
        self.assertEqual(got["requires_python"], ">=3.10")
        self.assertEqual(got["deps"], {"frappe": ">=15.0.0,<16.0.0", "erpnext": ">=15.0.0,<16.0.0"})

    def test_missing_tables(self):
        got = deps.read_pyproject("[build-system]\nrequires = ['flit']\n")
        self.assertEqual(got, {"name": "", "requires_python": "", "deps": {}, "optional": {}, "requirements": []})


class ReadHooksTest(unittest.TestCase):
    def test_both_spellings_of_required_apps(self):
        got = deps.read_hooks('app_name = "x"\nrequired_apps = ["frappe/erpnext", "hrms"]\n')
        self.assertEqual(got["required_apps"], ["erpnext", "hrms"])
        self.assertEqual(got["app_name"], "x")

    def test_missing_required_apps(self):
        got = deps.read_hooks('app_title = "X App"\napp_description = "Does x"\n')
        self.assertEqual(got["required_apps"], [])
        self.assertEqual(got["app_title"], "X App")
        self.assertEqual(got["app_description"], "Does x")

    def test_code_is_not_executed(self):
        got = deps.read_hooks('import os\nraise SystemExit(1)\nrequired_apps = ["erpnext"]\n')
        self.assertEqual(got["required_apps"], ["erpnext"])

    def test_non_literal_value_is_skipped(self):
        got = deps.read_hooks('required_apps = get_apps()\napp_title = "T"\n')
        self.assertEqual(got["required_apps"], [])
        self.assertEqual(got["app_title"], "T")

    def test_syntax_error_gives_empty_result(self):
        self.assertEqual(deps.read_hooks("def (:")["required_apps"], [])


class RangeTest(unittest.TestCase):
    def test_admits_major(self):
        self.assertTrue(deps.admits_major(">=15.0.0,<16.0.0", 15))
        self.assertFalse(deps.admits_major(">=15.0.0,<16.0.0", 16))
        self.assertFalse(deps.admits_major(">=15.0.0,<16.0.0", 14))
        self.assertTrue(deps.admits_major(">=15.116.1,<17.0.0", 16))
        self.assertTrue(deps.admits_major(">=15.111.0,<16.0.0", 15))
        self.assertTrue(deps.admits_major("", 16))
        self.assertTrue(deps.admits_major("<16.5.0", 16))
        self.assertTrue(deps.admits_major("==15.*", 15))
        self.assertFalse(deps.admits_major("~=15.2", 16))

    def test_admits_version(self):
        self.assertTrue(deps.admits_version(">=3.10", (3, 11)))
        self.assertFalse(deps.admits_version(">=3.14", (3, 11)))
        self.assertTrue(deps.admits_version(">=3.14,<3.15", (3, 14)))
        self.assertFalse(deps.admits_version(">=3.10,<3.14", (3, 14)))
        self.assertTrue(deps.admits_version("", (3, 11)))
        self.assertTrue(deps.admits_version(">=3.11.0", (3, 11)))
        self.assertTrue(deps.admits_version("<=3.11.0", (3, 11)))
        self.assertFalse(deps.admits_version(">3.11.0", (3, 11)))
        self.assertTrue(deps.admits_version("==3.11", (3, 11, 4)))

    def test_supported_majors(self):
        self.assertEqual(deps.supported_majors(">=15.0.0,<16.0.0"), [15])
        self.assertEqual(deps.supported_majors(">=15.0.0,<17.0.0"), [15, 16])


class InspectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_normal_app(self):
        repo = make_repo(self.tmp.name, "lending", {
            "pyproject.toml": PYPROJECT,
            "lending/hooks.py": 'app_name = "lending"\napp_title = "Frappe Lending"\n'
                                'app_description = "Loans"\nrequired_apps = ["erpnext"]\n',
        })
        info = deps.inspect(repo, "version-15")
        self.assertEqual(info.app_name, "lending")
        self.assertEqual(info.app_title, "Frappe Lending")
        self.assertEqual(info.app_description, "Loans")
        self.assertEqual(info.requires_python, ">=3.10")
        self.assertEqual(info.requires, {"frappe": ">=15.0.0,<16.0.0", "erpnext": ">=15.0.0,<16.0.0"})

    def test_node_floor_from_nested_package_json(self):
        repo = make_repo(self.tmp.name, "fac", {
            "pyproject.toml": '[project]\nname = "fac"\n',
            "fac/hooks.py": 'app_name = "fac"\n',
            "package.json": '{"engines": {"node": ">=18"}}',
            "fac/chat/frontend/package.json": '{"engines": {"node": ">=22.12.0"}}',
            "fac/x/node_modules/dep/package.json": '{"engines": {"node": ">=30"}}',
        })
        self.assertEqual(deps.inspect(repo, "version-15").requires_node, 22)

    def test_node_floor(self):
        self.assertEqual(deps.node_floor(">=22.12.0"), 22)
        self.assertEqual(deps.node_floor("^18 || ^20"), 18)
        self.assertEqual(deps.node_floor(">=18 <23"), 18)
        self.assertEqual(deps.node_floor(""), 0)
        self.assertEqual(deps.read_node_floor("not json"), 0)
        self.assertEqual(deps.read_node_floor('{"engines": "x"}'), 0)

    def test_hooks_adds_apps_missing_from_pyproject(self):
        repo = make_repo(self.tmp.name, "ic", {
            "pyproject.toml": '[project]\nname = "india_compliance"\n'
                              '[tool.bench.frappe-dependencies]\nfrappe = ">=15.0.0,<16.0.0"\n',
            "india_compliance/hooks.py": 'required_apps = ["frappe/erpnext"]\n',
        })
        info = deps.inspect(repo, "version-15")
        self.assertEqual(info.requires, {"frappe": ">=15.0.0,<16.0.0", "erpnext": ""})

    def test_hyphenated_project_name(self):
        repo = make_repo(self.tmp.name, "hy", {
            "pyproject.toml": '[project]\nname = "my-app"\n',
            "my_app/hooks.py": 'app_title = "My App"\nrequired_apps = ["erpnext"]\n',
        })
        info = deps.inspect(repo, "version-15")
        self.assertEqual(info.app_name, "my_app")
        self.assertEqual(info.requires, {"erpnext": ""})

    def test_app_with_only_hooks(self):
        repo = make_repo(self.tmp.name, "old", {
            "notes.txt": "x",
            "old_app/hooks.py": 'app_name = "old_app"\nrequired_apps = ["erpnext"]\n',
            "extras/index.txt": "x",
        })
        info = deps.inspect(repo, "version-15")
        self.assertEqual(info.app_name, "old_app")
        self.assertEqual(info.app_title, "old_app")
        self.assertEqual(info.requires, {"erpnext": ""})

    def test_repo_with_neither_file(self):
        repo = make_repo(self.tmp.name, "plain", {"notes.txt": "x"})
        with self.assertRaises(deps.NotAFrappeApp):
            deps.inspect(repo, "version-15")

    def test_tag_can_be_inspected(self):
        repo = make_repo(self.tmp.name, "tagged", {
            "pyproject.toml": '[project]\nname = "tagged"\n', "tagged/hooks.py": 'app_title = "Tagged"\n'})
        subprocess.run(["git", "tag", "v1.2.3"], cwd=repo, check=True)
        self.assertEqual(deps.inspect(repo, "v1.2.3").app_title, "Tagged")

    def test_slow_file_scan_does_not_fail_inspect(self):
        repo = make_repo(self.tmp.name, "slow", {
            "pyproject.toml": '[project]\nname = "slow"\n', "slow/hooks.py": 'app_title = "Slow"\n',
            "slow/api.py": "import erpnext\n"})
        real = deps._git

        def git(args, **kw):
            if "checkout" in args:
                raise deps.InspectError("git checkout timed out")
            return real(args, **kw)
        deps._git = git
        try:
            info = deps.inspect(repo, "version-15")
        finally:
            deps._git = real
        self.assertEqual((info.app_title, info.uses, info.scanned), ("Slow", [], False))

    def test_no_scan_reads_no_python_files(self):
        repo = make_repo(self.tmp.name, "quick", {
            "pyproject.toml": '[project]\nname = "quick"\n', "quick/hooks.py": 'app_title = "Quick"\n',
            "quick/api.py": "import erpnext\n"})
        self.assertEqual(deps.inspect(repo, "version-15", scan=False).uses, [])
        self.assertTrue(deps.inspect(repo, "version-15").uses)

    def test_missing_branch(self):
        repo = make_repo(self.tmp.name, "b", {"notes.txt": "x"})
        with self.assertRaises(deps.InspectError):
            deps.inspect(repo, "version-99")


CATALOG = {
    "frappe_versions": {
        "version-15": {"title": "Version 15", "python": "3.11", "node": "18", "default": True},
        "version-16": {"title": "Version 16", "python": "3.14", "node": "24"},
    },
    "apps": {
        "frappe": {"title": "Frappe", "repo": "r/frappe", "requires": [],
                   "branches": {"version-15": "version-15", "version-16": "version-16"}},
        "erpnext": {"title": "ERPNext", "repo": "r/erpnext", "requires": ["frappe"],
                    "branches": {"version-15": "version-15", "version-16": "version-16"}},
        "lending": {"title": "Lending", "repo": "r/lending", "requires": ["frappe", "erpnext"],
                    "branches": {"version-15": "version-15", "version-16": "version-16"}},
        "pc": {"title": "Platform Commons", "repo": "r/pc", "requires": ["frappe", "erpnext"],
               "branches": {"version-15": "main"}},
    },
}


def info(name, requires=None, python="", node=0):
    return deps.AppInfo(name, name.title(), "", python, requires or {}, node)


def fake_inspect(table):
    def inspect(repo, branch):
        value = table[repo]
        if isinstance(value, Exception):
            raise value
        return value
    return inspect


def sel(name, version="version-15", **over):
    app = CATALOG["apps"][name]
    entry = {"repo": app["repo"], "branch": app["branches"][version], "title": app["title"], "added_for": None}
    entry.update(over)
    return entry


class ResolveTest(unittest.TestCase):
    def resolve(self, selected, table, version="version-15"):
        return deps.resolve(selected, CATALOG, version, inspect_fn=fake_inspect(table))

    def test_requirement_already_in_the_bench_is_not_fetched(self):
        res = deps.resolve({"lending": sel("lending")}, CATALOG, "version-15", present={"erpnext"},
                           inspect_fn=fake_inspect({"r/lending": info("lending", {"erpnext": ""})}))
        self.assertEqual((res.errors, res.order), ([], ["lending"]))

    def test_orders_by_declared_dependencies(self):
        res = self.resolve(
            {"lending": sel("lending"), "erpnext": sel("erpnext")},
            {"r/lending": info("lending", {"frappe": ">=15.0.0,<16.0.0", "erpnext": ">=15.0.0,<16.0.0"}),
             "r/erpnext": info("erpnext", {"frappe": ">=15.0.0,<16.0.0"})},
        )
        self.assertEqual(res.errors, [])
        self.assertEqual(res.order, ["erpnext", "lending"])

    def test_catalog_requires_used_when_app_declares_nothing(self):
        res = self.resolve(
            {"lending": sel("lending"), "erpnext": sel("erpnext")},
            {"r/lending": info("lending"), "r/erpnext": info("erpnext")},
        )
        self.assertEqual(res.order, ["erpnext", "lending"])
        self.assertTrue(any("Lending" in n for n in res.notices))

    def test_missing_dependency_is_added_from_catalog(self):
        res = self.resolve(
            {"lending": sel("lending")},
            {"r/lending": info("lending", {"erpnext": ""}), "r/erpnext": info("erpnext")},
        )
        self.assertEqual(res.errors, [])
        self.assertEqual(res.order, ["erpnext", "lending"])
        self.assertEqual(res.apps["erpnext"]["added_for"], "Lending")
        self.assertEqual(res.apps["erpnext"]["branch"], "version-15")

    def test_dependency_of_a_dependency_is_followed(self):
        custom = {"repo": "r/custom", "branch": "main", "title": "Custom", "added_for": None}
        res = self.resolve(
            {"custom": custom},
            {"r/custom": info("custom", {"lending": ""}),
             "r/lending": info("lending", {"erpnext": ""}),
             "r/erpnext": info("erpnext")},
        )
        self.assertEqual(res.errors, [])
        self.assertEqual(res.order, ["erpnext", "lending", "custom"])

    def test_dependency_not_available_for_version(self):
        custom = {"repo": "r/custom", "branch": "main", "title": "Custom", "added_for": None}
        res = self.resolve({"custom": custom}, {"r/custom": info("custom", {"pc": ""})}, "version-16")
        self.assertEqual(len(res.errors), 1)
        self.assertIn("Platform Commons", res.errors[0])
        self.assertIn("Version 16", res.errors[0])

    def test_dependency_not_in_catalog(self):
        custom = {"repo": "r/custom", "branch": "main", "title": "Custom", "added_for": None}
        res = self.resolve({"custom": custom}, {"r/custom": info("custom", {"telephony": ""})})
        self.assertEqual(len(res.errors), 1)
        self.assertIn("telephony", res.errors[0])
        self.assertIn("custom app", res.errors[0])

    def test_frappe_range_mismatch(self):
        res = self.resolve(
            {"lending": sel("lending"), "erpnext": sel("erpnext", "version-16")},
            {"r/lending": info("lending", {"frappe": ">=15.0.0,<16.0.0", "erpnext": ""}),
             "r/erpnext": info("erpnext", {"frappe": ">=16.0.0,<17.0.0"})},
            "version-16",
        )
        self.assertEqual(len(res.errors), 1)
        self.assertIn("Lending", res.errors[0])
        self.assertIn("supports Frappe 15, not 16", res.errors[0])

    def test_app_to_app_range_mismatch(self):
        res = self.resolve(
            {"lending": sel("lending", "version-16"), "erpnext": sel("erpnext")},
            {"r/lending": info("lending", {"erpnext": ">=16.0.0,<17.0.0"}),
             "r/erpnext": info("erpnext")},
        )
        self.assertEqual(len(res.errors), 1)
        self.assertIn("ERPNext", res.errors[0])

    def test_app_range_not_checked_for_unversioned_branch(self):
        res = self.resolve(
            {"lending": sel("lending"), "erpnext": sel("erpnext", branch="develop")},
            {"r/lending": info("lending", {"erpnext": ">=15.0.0,<16.0.0"}), "r/erpnext": info("erpnext")},
        )
        self.assertEqual(res.errors, [])

    def test_ties_keep_the_order_the_apps_were_given_in(self):
        # apps that declare nothing are installed in the order of the user's list
        custom = {"repo": "r/custom", "branch": "main", "title": "Custom", "added_for": None}
        res = self.resolve(
            {"custom": custom, "lending": sel("lending"), "erpnext": sel("erpnext")},
            {"r/custom": info("custom"), "r/lending": info("lending", {"erpnext": ""}), "r/erpnext": info("erpnext")},
        )
        self.assertEqual(res.order, ["custom", "erpnext", "lending"])

    def test_app_range_is_checked_against_a_version_tag(self):
        res = self.resolve(
            {"lending": sel("lending"), "erpnext": sel("erpnext", branch="v16.2.0")},
            {"r/lending": info("lending", {"erpnext": ">=15.0.0,<16.0.0"}), "r/erpnext": info("erpnext")},
        )
        self.assertEqual(len(res.errors), 1)
        ok = self.resolve(
            {"lending": sel("lending"), "erpnext": sel("erpnext", branch="v15.115.0")},
            {"r/lending": info("lending", {"erpnext": ">=15.0.0,<16.0.0"}), "r/erpnext": info("erpnext")},
        )
        self.assertEqual(ok.errors, [])

    def test_python_mismatch(self):
        res = self.resolve({"erpnext": sel("erpnext")}, {"r/erpnext": info("erpnext", python=">=3.14")})
        self.assertEqual(len(res.errors), 1)
        self.assertIn("Python", res.errors[0])

    def test_cycle(self):
        a = {"repo": "r/a", "branch": "main", "title": "A", "added_for": None}
        b = {"repo": "r/b", "branch": "main", "title": "B", "added_for": None}
        res = self.resolve({"a": a, "b": b}, {"r/a": info("a", {"b": ""}), "r/b": info("b", {"a": ""})})
        self.assertTrue(any("cycle" in e for e in res.errors))

    def test_node_is_raised_to_what_an_app_needs(self):
        res = self.resolve({"lending": sel("lending"), "erpnext": sel("erpnext")},
                           {"r/lending": info("lending", node=22), "r/erpnext": info("erpnext", node=20)})
        self.assertEqual(res.node, "22")
        self.assertTrue(any("Node 22 instead of 18" in n for n in res.notices))

    def test_node_stays_when_apps_need_no_newer_one(self):
        res = self.resolve({"erpnext": sel("erpnext")}, {"r/erpnext": info("erpnext", node=16)})
        self.assertEqual((res.node, res.notices), ("18", []))

    def test_inspect_failure_is_reported_and_catalog_order_kept(self):
        res = self.resolve(
            {"lending": sel("lending"), "erpnext": sel("erpnext")},
            {"r/lending": deps.InspectError("no access"), "r/erpnext": info("erpnext")},
        )
        self.assertTrue(any("no access" in e for e in res.errors))
        self.assertEqual(res.order, ["erpnext", "lending"])


class GitCwdTest(unittest.TestCase):
    def test_lookups_do_not_take_the_config_of_the_folder_the_wizard_runs_in(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            repo, here = Path(tmp) / "remote", Path(tmp) / "wizard"
            subprocess.run(["git", "init", "-q", "--bare", str(repo)], check=True)
            subprocess.run(["git", "init", "-q", str(here)], check=True)
            # like bench-wizard's own clone: a local setting that would break every lookup run from inside it
            subprocess.run(["git", "-C", str(here), "config", "protocol.file.allow", "never"], check=True)
            old = os.getcwd()
            os.chdir(here)
            try:
                inside = subprocess.run(["git", "ls-remote", f"file://{repo}"], capture_output=True)
                self.assertNotEqual(inside.returncode, 0)  # the setting does bite from inside
                self.assertEqual(deps._git(["ls-remote", f"file://{repo}"]).returncode, 0)
            finally:
                os.chdir(old)


class InferredOrderTest(unittest.TestCase):
    """Apps that customize another app's DocTypes or use its code, without declaring it."""

    def test_readers(self):
        hooks = ('override_doctype_class = {"Sales Invoice": "acme.overrides.SI"}\n'
                 'doc_events = {"*": {"on_update": "acme.x"}, "Customer": {"validate": "acme.y"}}\n'
                 'override_whitelisted_methods = {"erpnext.selling.get_items": "acme.api.get_items"}\n')
        self.assertCountEqual(deps.read_customizations(hooks), [
            ("doctype", "Sales Invoice", "overrides the Sales Invoice class"),
            ("doctype", "Customer", "hooks into Customer events"),
            ("module", "acme", "names acme.overrides.SI in hooks.py"),
            ("module", "acme", "names acme.x in hooks.py"),
            ("module", "acme", "names acme.y in hooks.py"),
            ("module", "erpnext", "names erpnext.selling.get_items in hooks.py"),
            ("module", "acme", "names acme.api.get_items in hooks.py")])
        fixture = json.dumps([{"doctype": "Custom Field", "dt": "Salary Slip"}, {"doctype": "Role", "role_name": "X"}])
        self.assertEqual(deps.read_fixture_uses("acme/fixtures/custom_field.json", fixture),
                         [("doctype", "Salary Slip", "adds Custom Field to Salary Slip (fixtures/custom_field.json)")])
        self.assertEqual(deps.read_fixture_uses("x.json", "not json"), [])
        self.assertEqual([t for _, t, _ in deps.read_imports("a.py", "import json\nfrom erpnext.x import y\n  import hrms\nfrom . import z\n")],
                         ["json", "erpnext", "hrms"])

    def test_inspect_reads_fixtures_imports_and_own_doctypes_from_a_blobless_clone(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp, "acme", {
                "pyproject.toml": '[project]\nname = "acme"\n',
                "acme/hooks.py": 'doc_events = {"Customer": {"validate": "acme.api.v"}}\n',
                "acme/api.py": "from erpnext.selling import x\n",
                "acme/fixtures/custom_field.json": json.dumps([{"doctype": "Custom Field", "dt": "Salary Slip"},
                                                               {"doctype": "Custom Field", "dt": "Salary Slip"}]),
                "acme/acme/doctype/acme_settings/acme_settings.json": "{}",
            })
            subprocess.run(["git", "config", "uploadpack.allowFilter", "true"], cwd=repo, check=True)
            info = deps.inspect(f"file://{repo}", "version-15")
        self.assertEqual(info.doctypes, {"acme_settings"})
        self.assertEqual(sorted((k, t) for k, t, _ in info.uses),
                         [("doctype", "Customer"), ("doctype", "Salary Slip"), ("module", "acme"), ("module", "erpnext")])

    def resolve(self, infos, picked, present=()):
        apps = {n: {"repo": f"r/{n}", "branch": "version-15", "title": n.title(), "added_for": None} for n in picked}
        return deps.resolve(apps, CATALOG, "version-15", fake_inspect({f"r/{n}": i for n, i in infos.items()}), present)

    def test_custom_app_goes_after_the_app_whose_doctypes_it_customizes(self):
        hr = deps.AppInfo("hr", "Hr", "", "", {}, doctypes=frozenset({"salary_slip"}))
        acme = deps.AppInfo("acme", "Acme", "", "", {}, uses=[("doctype", "Salary Slip", "adds Custom Field to Salary Slip")])
        res = self.resolve({"hr": hr, "acme": acme}, ["acme", "hr"])
        self.assertEqual(res.order, ["hr", "acme"])
        self.assertEqual(res.apps["acme"]["after"], ["Acme after Hr: it adds Custom Field to Salary Slip"])
        self.assertEqual(res.errors, [])

    def test_an_app_whose_files_were_not_read_is_named_on_review(self):
        acme = deps.AppInfo("acme", "Acme", "", "", {}, scanned=False)
        res = self.resolve({"acme": acme}, ["acme"])
        self.assertTrue(any(n.startswith("Acme: its files could not be read in time") for n in res.notices))

    def test_declared_order_wins_over_an_inferred_one(self):
        hr = deps.AppInfo("hr", "Hr", "", "", {"acme": ""}, doctypes=frozenset({"salary_slip"}))
        acme = deps.AppInfo("acme", "Acme", "", "", {}, uses=[("doctype", "Salary Slip", "a"), ("module", "hr", "b")])
        res = self.resolve({"hr": hr, "acme": acme}, ["hr", "acme"])
        self.assertEqual(res.order, ["acme", "hr"])
        self.assertEqual(len(res.notices), 1)
        self.assertIn("that order is kept", res.notices[0])

    def test_a_catalog_app_used_but_not_picked_is_suggested_not_added(self):
        acme = deps.AppInfo("acme", "Acme", "", "", {}, uses=[
            ("module", "erpnext", "imports erpnext in acme/api.py"), ("module", "requests", "imports requests"),
            ("module", "pc", "imports pc"), ("module", "frappe", "imports frappe")])
        res = self.resolve({"acme": acme}, ["acme"])
        self.assertEqual(res.order, ["acme"])
        self.assertEqual(res.suggest, [{"app": "erpnext", "title": "ERPNext", "why": "Acme imports erpnext in acme/api.py"},
                                       {"app": "pc", "title": "Platform Commons", "why": "Acme imports pc"}])
        self.assertEqual([s["app"] for s in self.resolve({"acme": acme}, ["acme"], present={"erpnext"}).suggest], ["pc"])
        res16 = deps.resolve({"acme": {"repo": "r/acme", "branch": "version-16", "title": "Acme", "added_for": None}},
                             CATALOG, "version-16", fake_inspect({"r/acme": acme}))
        self.assertIn("Platform Commons is not available for this version", " ".join(res16.notices))
