import os
import subprocess
import tempfile
import types
import unittest
from pathlib import Path

from bench_wizard import compat, deps
from bench_wizard.deps import AppInfo

FRAPPE_PYPROJECT = '''[project]
name = "frappe"
dynamic = ["version"]
dependencies = [
    # core dependencies
    "PyMySQL==1.1.2",
    "PyPika @ git+https://github.com/frappe/pypika@7ef6e40",
    "rq[redis]~=2.0",
    "markdown~=3.5.1; python_version >= '3.10'",
]
'''
CRM_PYPROJECT = '''[project]
name = "crm"
dependencies = []

[tool.bench.frappe-dependencies]
frappe = ">=15.0.0,<16.0.0"

[tool.bench.optional-frappe-dependencies]
whatsapp = ">=1.7.0,<2.0.0"
'''


def app(folder, name, version, pyproject):
    (folder / "apps" / name / name).mkdir(parents=True)
    (folder / "apps" / name / name / "__init__.py").write_text(f'__version__ = "{version}"\n')
    (folder / "apps" / name / "pyproject.toml").write_text(pyproject)


class CompatTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bench = Path(tmp.name)
        app(self.bench, "frappe", "15.40.2", FRAPPE_PYPROJECT)
        app(self.bench, "crm", "1.3.0", CRM_PYPROJECT)

    def test_reads_arrays_with_comments_brackets_and_urls(self):
        self.assertEqual(deps.read_array(FRAPPE_PYPROJECT, "project", "dependencies"),
                         ["PyMySQL==1.1.2", "PyPika @ git+https://github.com/frappe/pypika@7ef6e40", "rq[redis]~=2.0",
                          "markdown~=3.5.1; python_version >= '3.10'"])
        self.assertEqual(deps.read_array(CRM_PYPROJECT, "project", "dependencies"), [])
        self.assertEqual(deps.read_array(CRM_PYPROJECT, "project", "nothing"), [])
        self.assertEqual(deps.read_pyproject(CRM_PYPROJECT)["optional"], {"whatsapp": ">=1.7.0,<2.0.0"})
        self.assertEqual((deps.version_tuple("16.0.0-dev"), deps.version_tuple("1.2b1")), ((16, 0, 0), (1, 2)))

    def test_version_ranges_are_checked_both_ways(self):
        bench = compat.bench_apps(str(self.bench))
        self.assertEqual(bench["frappe"]["version"], "15.40.2")
        fits = AppInfo("helpdesk", "Helpdesk", "", "", {"frappe": ">=15.30.0,<16.0.0"}, version="1.0.0")
        self.assertEqual(compat.version_problems(bench, {"helpdesk": fits}), [])
        too_new = AppInfo("helpdesk", "Helpdesk", "", "", {"frappe": ">=15.50.0"}, optional={"crm": ">=2.0.0"},
                          version="1.0.0")
        self.assertEqual(compat.version_problems(bench, {"helpdesk": too_new}),
                         ["helpdesk needs frappe >=15.50.0, but this bench has frappe 15.40.2",
                          "helpdesk works with crm >=2.0.0, but this bench has crm 1.3.0"])
        # the other way: crm on the bench declares which whatsapp it works with
        whatsapp = AppInfo("whatsapp", "WhatsApp", "", "", {}, version="2.0.0")
        self.assertEqual(compat.version_problems(bench, {"whatsapp": whatsapp}),
                         ["crm on this bench works with whatsapp >=1.7.0,<2.0.0, but the branch picked is whatsapp 2.0.0"])
        # an optional app the bench does not have is not needed
        absent = AppInfo("x", "X", "", "", {}, optional={"insights": ">=9"}, version="1.0.0")
        self.assertEqual(compat.version_problems(bench, {"x": absent}), [])

    def test_pip_dry_run_carries_the_other_apps_requirements_as_constraints(self):
        (self.bench / "env" / "bin").mkdir(parents=True)
        (self.bench / "env" / "bin" / "python").write_text("")
        bench = compat.bench_apps(str(self.bench))
        seen = []

        def run(argv, **kw):
            constraints = Path(argv[argv.index("-c") + 1]).read_text().split()
            seen.append((argv, constraints))
            if "PyMySQL==1.1.0" in argv:
                return types.SimpleNamespace(returncode=1, stdout="", stderr=(
                    "ERROR: Cannot install PyMySQL==1.1.0 because these package versions have conflicting dependencies.\n"
                    "ERROR: ResolutionImpossible: for help visit https://pip.pypa.io\n"))
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        new = {"acme": AppInfo("acme", "Acme", "", "", {}, requirements=["PyMySQL==1.1.0"])}
        problem = compat.pip_problem(str(self.bench), new, bench, run)
        self.assertIn("Cannot install PyMySQL==1.1.0", problem)
        self.assertIn("PyMySQL==1.1.2  # frappe", problem)
        argv, constraints = seen[0]
        self.assertEqual(argv[1:5], ["-m", "pip", "install", "--dry-run"])
        self.assertIn("PyMySQL==1.1.2", constraints)
        self.assertFalse([c for c in constraints if "pypika" in c.lower() or "rq" in c])  # no URLs, no extras
        ok = {"acme": AppInfo("acme", "Acme", "", "", {}, requirements=["six"])}
        self.assertEqual(compat.pip_problem(str(self.bench), ok, bench, run), "")
        self.assertEqual(compat.pip_problem(str(self.bench), {"a": AppInfo("a", "A", "", "", {})}, bench, run), "")

    def test_pip_without_dry_run_falls_back_to_uv_and_offline_is_unknown(self):
        (self.bench / "env" / "bin").mkdir(parents=True)
        (self.bench / "env" / "bin" / "python").write_text("")
        bench = compat.bench_apps(str(self.bench))
        new = {"acme": AppInfo("acme", "Acme", "", "", {}, requirements=["six"])}
        tried = []

        def run(argv, **kw):
            tried.append(argv[0])
            if argv[0] != "uv":
                return types.SimpleNamespace(returncode=2, stdout="", stderr="no such option: --dry-run")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        self.assertEqual(compat.pip_problem(str(self.bench), new, bench, run), "")
        self.assertEqual(tried[-1], "uv")
        offline = lambda argv, **kw: types.SimpleNamespace(returncode=1, stdout="", stderr="Could not fetch URL: connection refused")
        self.assertIsNone(compat.pip_problem(str(self.bench), new, bench, offline))
        notices = compat.check(str(self.bench), new, offline)
        self.assertIn("PyPI check skipped", notices[0])
        self.assertEqual(compat.check(str(self.bench), {}), [])
