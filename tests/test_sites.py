import io
import json
import os
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path

from bench_wizard import snapshot, frappecloud, planner, sites
from tests.test_projects import make_bench


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                            GIT_COMMITTER_EMAIL="t@t"))


class SitesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bench = make_bench(self.root / "bench", sites=("a.localhost", "b.localhost"))

    def test_apps_report_branch_changes_and_commits_behind_after_a_fetch(self):
        remote = self.root / "remote"
        git(self.root, "init", "-q", "-b", "version-15", str(remote))
        git(remote, "commit", "-q", "--allow-empty", "-m", "one")
        app = Path(self.bench) / "apps" / "erpnext"
        git(self.root, "clone", "-q", "--origin", "upstream", str(remote), str(app))
        for n in ("two", "three"):
            git(remote, "commit", "-q", "--allow-empty", "-m", n)
        (Path(self.bench) / "apps" / "frappe" / ".git").mkdir()  # broken: reported, not fatal
        before = {a["name"]: a for a in sites.apps(self.bench)}
        self.assertEqual(list(before), ["frappe", "erpnext"])
        self.assertTrue(before["frappe"]["error"])
        e = before["erpnext"]
        self.assertEqual((e["branch"], e["upstream"], e["behind"], e["changed"]), ("version-15", "upstream/version-15", 0, False))
        after = {a["name"]: a for a in sites.apps(self.bench, fetch=True)}
        self.assertEqual(after["erpnext"]["behind"], 2)

    def test_switch_steps_move_a_shallow_clone_and_keep_local_work(self):
        remote = self.root / "remote"
        git(self.root, "init", "-q", "-b", "version-15", str(remote))
        (remote / "f.txt").write_text("15\n")
        git(remote, "add", "f.txt")
        git(remote, "commit", "-q", "-m", "one")
        git(remote, "checkout", "-q", "-b", "version-16")
        (remote / "f.txt").write_text("16\n")
        git(remote, "commit", "-q", "-am", "two")
        git(remote, "checkout", "-q", "version-15")
        app = Path(self.bench) / "apps" / "erpnext"
        # how bench get-app clones: one branch, one commit deep, remote named upstream
        git(self.root, "clone", "-q", "--depth", "1", "--branch", "version-15", "--origin", "upstream", f"file://{remote}", str(app))
        (app / "f.txt").write_text("my work\n")
        run = lambda steps: [subprocess.run(s.argv, cwd=s.cwd, check=True, capture_output=True,
                                            env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                                                     GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")) for s in steps]
        run(planner.switch_steps(self.bench, "erpnext", "version-16", "upstream", stash=True))
        state = {a["name"]: a for a in sites.apps(self.bench)}["erpnext"]
        self.assertEqual((state["branch"], state["upstream"], state["changed"]), ("version-16", "upstream/version-16", False))
        self.assertEqual((app / "f.txt").read_text(), "16\n")
        self.assertTrue((app / ".git" / "shallow").exists())  # still shallow: not the app's whole history
        self.assertEqual(sorted(sites.local_branches(self.bench, "erpnext")), ["version-15", "version-16"])
        run(planner.switch_steps(self.bench, "erpnext", "version-15"))  # back, to the branch it already has
        git(app, "stash", "pop", "-q")
        self.assertEqual((app / "f.txt").read_text(), "my work\n")

    def test_backups_pair_their_files_newest_first_including_frappe_cloud_downloads(self):
        backups = Path(self.bench) / "sites" / "a.localhost" / "private" / "backups"
        backups.mkdir(parents=True)
        for name in ("20260101_000000-a_localhost-database.sql.gz", "20260101_000000-a_localhost-files.tar"):
            (backups / name).write_bytes(b"x" * 10)
        cloud = Path(self.bench) / "fc-backups" / "shop.frappe.cloud"
        cloud.mkdir(parents=True)
        (cloud / "20260202_000000-shop_frappe_cloud-database.sql.gz").write_bytes(b"y")
        os.utime(backups / "20260101_000000-a_localhost-database.sql.gz", (1, 1))
        found = sites.backups(self.bench)
        self.assertEqual([b["site"] for b in found], ["shop.frappe.cloud (Frappe Cloud)", "a.localhost"])
        self.assertTrue(found[1]["public"].endswith("-files.tar"))
        self.assertEqual((found[1]["private"], found[1]["size"]), ("", 20))

    def test_logs_are_read_from_an_offset_and_again_after_rotation(self):
        logs = Path(self.bench) / "logs"
        logs.mkdir()
        (logs / "web.log").write_text("one\n\x1b[31mERROR\x1b[0m two\n")
        first = sites.read_log(self.bench, "web.log")
        self.assertEqual(first["text"], "one\nERROR two\n")
        with open(logs / "web.log", "a") as fh:
            fh.write("three\n")
        self.assertEqual(sites.read_log(self.bench, "web.log", first["offset"])["text"], "three\n")
        (logs / "web.log").write_text("new\n")  # rotated: shorter than the offset
        self.assertEqual(sites.read_log(self.bench, "web.log", first["offset"] + 6)["text"], "new\n")
        self.assertEqual([l["name"] for l in sites.logs(self.bench)], ["web.log"])
        for bad in ("../sites/a.localhost/site_config.json", ".hidden", ""):
            with self.assertRaises(sites.SiteError):
                sites.read_log(self.bench, bad)

    def test_config_hides_secrets_and_keeps_them_when_saved_back(self):
        path = Path(self.bench) / "sites" / "a.localhost" / "site_config.json"
        path.write_text(json.dumps({"db_name": "_abc", "db_password": "pw", "encryption_key": "k", "developer_mode": 0}))
        text = sites.read_config(self.bench, "a.localhost")
        self.assertNotIn('"pw"', text)
        edited = json.loads(text)
        edited["developer_mode"] = 1
        sites.write_config(self.bench, "a.localhost", json.dumps(edited))
        self.assertEqual(json.loads(path.read_text()),
                         {"db_name": "_abc", "db_password": "pw", "encryption_key": "k", "developer_mode": 1})
        for bad in ("[1]", "{", json.dumps({"developer_mode": 1})):
            with self.assertRaises(sites.SiteError):
                sites.write_config(self.bench, "a.localhost", bad)
        with self.assertRaises(sites.SiteError):
            sites.read_config(self.bench, "../a.localhost")

    def test_config_refuses_to_change_the_database_login_or_encryption_key(self):
        path = Path(self.bench) / "sites" / "a.localhost" / "site_config.json"
        stored = {"db_name": "_abc", "db_password": "pw", "encryption_key": "k", "developer_mode": 0}
        path.write_text(json.dumps(stored))
        shown = json.loads(sites.read_config(self.bench, "a.localhost"))
        for change in ({"encryption_key": "new"}, {"db_password": "new"}, {"db_name": "_other"},
                       {"db_host": "10.0.0.5"}):
            with self.assertRaises(sites.SiteError) as caught:
                sites.write_config(self.bench, "a.localhost", json.dumps(dict(shown, developer_mode=1, **change)))
            self.assertIn(next(iter(change)), str(caught.exception))
        without_key = {k: v for k, v in shown.items() if k != "encryption_key"}
        with self.assertRaises(sites.SiteError):
            sites.write_config(self.bench, "a.localhost", json.dumps(without_key))
        self.assertEqual(json.loads(path.read_text()), stored)  # nothing was written

    def test_login_url_from_the_session_frappe_makes(self):
        ran = []

        def run(argv, **kw):
            ran.append((argv, kw["cwd"]))
            return subprocess.CompletedProcess(argv, 0, "some output\nabc123sid456\n", "")
        self.assertEqual(sites.login_url(self.bench, "a.localhost", 8001, run=run), "http://a.localhost:8001/app?sid=abc123sid456")
        self.assertEqual(ran[0][1], os.path.join(self.bench, "sites"))
        failing = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "Traceback\nredis.ConnectionError: refused\n")
        with self.assertRaisesRegex(sites.SiteError, "ConnectionError: refused"):
            sites.login_url(self.bench, "a.localhost", 8001, run=failing)
        os.makedirs(Path(self.bench) / "sites" / "nowhere.invalid")
        (Path(self.bench) / "sites" / "nowhere.invalid" / "site_config.json").write_text("{}")
        with self.assertRaisesRegex(sites.SiteError, "/etc/hosts"):
            sites.login_url(self.bench, "nowhere.invalid", 8001, run=run)

    def test_diagnose_names_the_patch_and_the_kind_of_failure(self):
        out = ("Migrating a.localhost\nExecuting erpnext.patches.v15_0.one in a.localhost (_abc)\n"
               "Executing erpnext.patches.v15_0.two in a.localhost (_abc)\nTraceback (most recent call last):\n"
               "pymysql.err.OperationalError: (1054, \"Unknown column 'qty' in 'field list'\")\n")
        found = sites.diagnose(out)
        self.assertEqual((found["patch"], found["site"], found["kind"]), ("erpnext.patches.v15_0.two", "a.localhost", "Missing column"))
        dated = sites.diagnose("Executing erpnext.patches.v14_0.x #2023-05-01 in b.local (_b)\nValueError: x\n")
        self.assertEqual((dated["patch"], dated["site"]), ("erpnext.patches.v14_0.x #2023-05-01", "b.local"))
        self.assertIn("Unknown column", found["error"])
        self.assertIsNone(sites.diagnose("Migrating a.localhost\nall good\n"))

    def test_diagnose_install_names_the_other_app_that_broke_it(self):
        failed = ('$ bench --site s install-app helpdesk\n'
                  '  File "apps/frappe/frappe/installer.py", line 328, in install_app\n'
                  '  File "apps/helpdesk/helpdesk/setup/install.py", line 174, in add_default_agent_groups\n'
                  '  File "apps/frappe/frappe/model/document.py", line 1510, in runner\n'
                  '  File "apps/informatics/informatics/informatics/api.py", line 97, in validate_unique_email_account\n'
                  "builtins.AttributeError: 'HDTeam' object has no attribute 'custom_email_account'\nexit code 1\n")
        found = sites.diagnose_install(failed, "helpdesk")
        self.assertEqual(found["kind"], "informatics broke it")
        self.assertIn("informatics/informatics/informatics/api.py:97", found["hint"])
        self.assertIn("custom_email_account", found["error"])
        # the app's own failure, or an earlier attempt's in the same log, blames no other app
        own = '$ bench --site s install-app helpdesk --force\n  File "/b/apps/helpdesk/x.py", line 1, in f\nValueError: x\n'
        self.assertIsNone(sites.diagnose_install(own, "helpdesk"))
        self.assertIsNone(sites.diagnose_install(failed + own, "helpdesk"))

    def test_diagnose_install_tells_a_version_mismatch_apart(self):
        failed = ('$ bench --site s install-app helpdesk --force\n'
                  '  File "apps/helpdesk/helpdesk/setup/welcome_ticket.py", line 77, in create_ticket\n'
                  '  File "apps/frappe/frappe/model/document.py", line 110, in import_controller\n'
                  '  File "<frozen importlib._bootstrap>", line 241, in _call_with_frames_removed\n'
                  '  File "apps/informatics/informatics/informatics/doctype/hd_ticket/hd_ticket.py", line 8, in <module>\n'
                  "builtins.ImportError: cannot import name 'get_comments' from 'helpdesk.helpdesk.doctype.hd_ticket.api' "
                  "(apps/helpdesk/helpdesk/helpdesk/doctype/hd_ticket/api.py)\nexit code 1\n")
        found = sites.diagnose_install(failed, "helpdesk")
        self.assertEqual(found["kind"], "informatics needs another helpdesk version")
        self.assertIn("get_comments from helpdesk.helpdesk.doctype.hd_ticket.api", found["hint"])
        self.assertIn("hd_ticket/hd_ticket.py:8", found["hint"])


def fake_bench(root, write_backup=True):
    """A bench with one site and a git app, and a `bench` on PATH that logs its arguments and makes backups."""
    bench = root / "b"
    (bench / "sites" / "a.localhost" / "private" / "backups").mkdir(parents=True)
    (bench / "sites" / "a.localhost" / "site_config.json").write_text("{}")
    app = bench / "apps" / "frappe"
    app.mkdir(parents=True)
    git = lambda *a: subprocess.run(["git", "-C", str(app), *a], check=True, capture_output=True)
    git("init", "-q", "-b", "version-15")
    (app / "x").write_text("1")
    git("add", "x")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "one")
    called = root / "called.txt"
    (root / "bin").mkdir()
    backup = ('if [ "$3" = backup ]; then d=sites/$2/private/backups; p=$d/20260101_000000-a_localhost; '
              ': > $p-database.sql.gz; : > $p-files.tar; : > $p-private-files.tar; fi\n') if write_backup else ""
    (root / "bin" / "bench").write_text(f'#!/bin/sh\necho "$*" >> {called}\n{backup}')
    (root / "bin" / "bench").chmod(0o755)
    called.write_text("")
    return bench, called


class PlansTest(unittest.TestCase):
    def test_migrate_can_back_up_each_site_first_in_the_same_step_and_keep_that_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            bench, called = fake_bench(Path(tmp))
            step, = planner.plan_migrate({"folder": str(bench), "sites": ["a.localhost"], "backup": True})
            self.assertEqual((step.id, step.argv[:2]), ("migrate-a.localhost", ["sh", "-c"]))
            result = subprocess.run(step.argv, cwd=step.cwd, env=dict(os.environ, PATH=f"{tmp}/bin:{os.environ['PATH']}"),
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(called.read_text().split("\n")[:2], ["--site a.localhost backup --with-files",
                                                                   "--site a.localhost migrate"])
            snap = snapshot.read(str(bench), "a.localhost")
            self.assertTrue(snap["db"].endswith("-a_localhost-database.sql.gz"))
            self.assertTrue(snap["public"].endswith("-files.tar"))
            self.assertEqual(snap["apps"]["frappe"]["branch"], "version-15")
            self.assertEqual(snap["moved"], [])

    def test_a_migrate_is_not_started_when_its_backup_cannot_be_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            bench, called = fake_bench(Path(tmp), write_backup=False)
            step, = planner.plan_migrate({"folder": str(bench), "sites": ["a.localhost"], "backup": True})
            result = subprocess.run(step.argv, cwd=step.cwd, env=dict(os.environ, PATH=f"{tmp}/bin:{os.environ['PATH']}"),
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("not found", result.stderr)
            self.assertNotIn("migrate", called.read_text())

    def test_undo_restores_the_kept_backup_and_can_move_apps_back(self):
        snap = {"db": "/b/sites/a.localhost/private/backups/x-database.sql.gz", "public": "/b/x-files.tar", "private": ""}
        steps = planner.plan_undo_migrate("/b", "a.localhost", snap, "rootpw")
        self.assertEqual([s.id for s in steps], ["restore", "clear-cache"])
        self.assertEqual(steps[0].argv, ["bench", "--site", "a.localhost", "restore", snap["db"], "--db-root-password",
                                         "rootpw", "--force", "--with-public-files", "/b/x-files.tar"])
        self.assertNotIn("rootpw", steps[0].display())
        back = planner.plan_undo_migrate("/b", "a.localhost", snap, "rootpw",
                                         [{"name": "erpnext", "branch": "version-15", "commit": "a" * 40}])
        self.assertEqual([s.id for s in back], ["revert-erpnext", "requirements", "restore", "clear-cache", "build"])
        self.assertEqual(back[0].argv[-2:], ["version-15", "a" * 40])
        self.assertIn("reset --keep", back[0].argv[2])
        self.assertEqual(back[0].cwd, "/b/apps/erpnext")
        for bad in ({"name": "erpnext", "branch": "version-15", "commit": "HEAD~1; rm"},
                    {"name": "erpnext", "branch": "--orphan", "commit": "a" * 40}):
            with self.assertRaises(planner.PlanError):
                planner.plan_undo_migrate("/b", "a.localhost", snap, "rootpw", [bad])
        with self.assertRaises(planner.PlanError):
            planner.plan_undo_migrate("/b", "a.localhost", snap, "")

    def test_linking_an_app_points_the_bench_at_the_clone_and_can_be_undone(self):
        with tempfile.TemporaryDirectory() as tmp:
            bench, clone = Path(tmp) / "b", Path(tmp) / "my_app"
            (bench / "apps").mkdir(parents=True)
            (bench / "sites").mkdir()
            (bench / "sites" / "apps.txt").write_text("frappe\nerpnext")  # no newline at the end, as bench leaves it
            (clone / "my_app").mkdir(parents=True)
            steps = planner.plan_link_app(str(bench), str(clone), "my_app", ["a.localhost"], node=True)
            self.assertEqual([s.id for s in steps], ["link", "apps-txt", "pip", "node", "build", "install-a.localhost",
                                                     "dev-a.localhost"])
            self.assertEqual(steps[2].argv[-2:], ["--editable", "apps/my_app"])
            for step in steps[:2] + steps[1:2]:  # adding it twice leaves one line
                subprocess.run(step.argv, cwd=step.cwd, check=True)
            self.assertEqual(os.path.realpath(bench / "apps" / "my_app"), os.path.realpath(clone))
            self.assertEqual((bench / "sites" / "apps.txt").read_text(), "frappe\nerpnext\nmy_app\n")
            for step in reversed(steps[:2]):
                subprocess.run(step.cleanup, cwd=step.cwd, check=True)
            self.assertFalse(os.path.lexists(bench / "apps" / "my_app"))
            self.assertTrue((clone / "my_app").is_dir())  # the clone itself is untouched
            self.assertEqual((bench / "sites" / "apps.txt").read_text(), "frappe\nerpnext\n")
        for bad in (("My-App", "/x"), ("my_app", "relative/path")):
            with self.assertRaises(planner.PlanError):
                planner.plan_link_app("/b", bad[1], bad[0])

    def test_skip_patch_marks_it_done_then_migrates_again(self):
        skip, migrate = planner.plan_skip_patch("/b", "a.localhost", "erpnext.patches.v15_0.two #2024-01-01")
        self.assertEqual(skip.argv[-3:], ["frappe.modules.patch_handler.update_patch_log", "--args",
                                          "['erpnext.patches.v15_0.two #2024-01-01']"])
        self.assertEqual(migrate.argv, ["bench", "--site", "a.localhost", "migrate"])
        quoted = planner.plan_skip_patch("/b", "a.localhost", "execute:frappe.db.sql(\"x'y\")")[0].argv[-1]
        import ast
        self.assertEqual(ast.literal_eval(quoted), ["execute:frappe.db.sql(\"x'y\")"])  # a literal, whatever it holds
        for bad in ("", "--help", "a\nb"):
            with self.assertRaises(planner.PlanError):
                planner.plan_skip_patch("/b", "a.localhost", bad)

    def test_app_update_and_upgrade_keep_a_backup_of_each_site_first(self):
        steps = planner.plan_app_update("/b", "erpnext", backup_sites=["a.localhost", "b.localhost"])
        self.assertEqual([s.id for s in steps], ["backup-a.localhost", "backup-b.localhost", "pull", "requirements",
                                                 "migrate", "build"])
        self.assertIn(planner.SNAPSHOT, steps[0].argv)
        self.assertEqual([s.id for s in planner.plan_app_update("/b", "erpnext", migrate=False, backup_sites=["a.localhost"])],
                         ["pull", "requirements", "build"])  # nothing to undo without a migrate

    def test_disk_check_counts_the_last_backup_or_the_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            bench, _ = fake_bench(Path(tmp))
            files = bench / "sites" / "a.localhost" / "public" / "files"
            files.mkdir(parents=True)
            (files / "big").write_bytes(b"x" * 1000)
            self.assertEqual(snapshot.estimate(str(bench), ["a.localhost"]), snapshot.GUESS + 1000)
            prefix = bench / "sites" / "a.localhost" / "private" / "backups" / "20260101-a"
            (Path(str(prefix) + "-database.sql.gz")).write_bytes(b"x" * 300)
            self.assertEqual(snapshot.estimate(str(bench), ["a.localhost"]), 300)
            self.assertTrue(snapshot.disk_row(str(bench), ["a.localhost"], 10 * 1024 ** 3)["ok"])
            row = snapshot.disk_row(str(bench), ["a.localhost"], 100 * 1024 ** 2)
            self.assertFalse(row["ok"])
            self.assertIn("Not enough disk", row["label"])

    def test_drop_hides_the_root_password_and_needs_one(self):
        step, = planner.plan_drop("/b", "a.localhost", "rootpw")
        self.assertNotIn("rootpw", step.display())
        with self.assertRaises(planner.PlanError):
            planner.plan_drop("/b", "a.localhost", "")

    def test_app_update_pulls_or_switches_then_brings_the_bench_along(self):
        pull = planner.plan_app_update("/b", "erpnext")
        self.assertEqual([s.id for s in pull], ["pull", "requirements", "migrate", "build"])
        self.assertEqual(pull[0].argv, ["bench", "update", "--pull", "--apps", "erpnext"])
        switch = planner.plan_app_update("/b", "erpnext", "version-16", "upstream", stash=True, migrate=False)
        self.assertEqual([s.id for s in switch], ["stash-erpnext", "fetch-erpnext", "switch-erpnext", "requirements", "build"])
        self.assertNotIn("-f", switch[2].argv)
        self.assertEqual(planner.plan_app_update("/b", "erpnext", "feature/x")[0].argv, ["git", "checkout", "feature/x", "--"])
        for bad in ("--force", "a/../b", "x.lock", ""):
            with self.assertRaises(planner.PlanError):
                planner.plan_app_update("/b", "erpnext", bad or None, "upstream") if bad else planner.switch_steps("/b", "erpnext", bad)
        with self.assertRaises(planner.PlanError):
            planner.plan_app_update("/b", "erpnext", "version-16", "--upload-pack=x")

    def test_download_keeps_the_signed_link_out_of_the_log_and_refuses_odd_ones(self):
        steps = planner.plan_download("/b", "shop.frappe.cloud", {"database": ("x-database.sql.gz", "https://s3/x?sig=SECRET")})
        self.assertTrue(steps[1].argv[-2].endswith("/b/fc-backups/shop.frappe.cloud/x-database.sql.gz"))
        self.assertNotIn("SECRET", steps[1].display())
        for name, url in (("../x", "https://s3/x"), ("x.sql.gz", "file:///etc/passwd")):
            with self.assertRaises(planner.PlanError):
                planner.plan_download("/b", "shop.frappe.cloud", {"database": (name, url)})


class FrappeCloudTest(unittest.TestCase):
    def reply(self, message):
        return lambda request, timeout: io.BytesIO(json.dumps({"message": message}).encode())

    def test_request_access_sends_a_code_and_keeps_the_token(self):
        sent = []

        def open_url(request, timeout):
            sent.append(request)
            return io.BytesIO(json.dumps({"message": {"token": "T", "approval_url": "https://cloud/approve"}}).encode())
        access = frappecloud.request_access("Shop.Frappe.Cloud", open_url=open_url)
        self.assertEqual(access["token"], "T")
        self.assertIn(f"code={access['code']}", sent[0].data.decode())
        self.assertIn("domain=shop.frappe.cloud", sent[0].data.decode())
        with self.assertRaises(frappecloud.CloudError):
            frappecloud.request_access("not a domain", open_url=open_url)

    def test_an_organisations_own_frappe_cloud_address_is_used_and_checked(self):
        sent = []

        def open_url(request, timeout):
            sent.append(request.full_url)
            return io.BytesIO(json.dumps({"message": {"token": "T"}}).encode())
        access = frappecloud.request_access("shop.example.com", "Cloud.Example.com/", open_url=open_url)
        self.assertEqual(access["url"], "https://cloud.example.com")
        self.assertTrue(sent[0].startswith("https://cloud.example.com/api/method/press.api.v1_migration.request_access"))
        for bad in ("http://cloud.example.com", "https://cloud.example.com/x", "https://user@cloud.example.com", "https://"):
            with self.assertRaises(frappecloud.CloudError):
                frappecloud.cloud_url(bad)

    def test_links_keep_only_https_and_name_each_file(self):
        found = frappecloud.links("T", "b1", open_url=self.reply({
            "database": "https://s3.example/b/20260101-shop-database.sql.gz?X-Sig=1", "public": "", "private": "http://x/y.tar"}))
        self.assertEqual(found, {"database": ("20260101-shop-database.sql.gz", "https://s3.example/b/20260101-shop-database.sql.gz?X-Sig=1")})

    def test_frappe_error_message_is_passed_on(self):
        def open_url(request, timeout):
            body = json.dumps({"_server_messages": json.dumps([json.dumps({"message": "<b>Invalid</b> token"})])}).encode()
            raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, io.BytesIO(body))
        with self.assertRaisesRegex(frappecloud.CloudError, "^Invalid token$"):
            frappecloud.call("get_status", "T", open_url=open_url)


class HealthTest(unittest.TestCase):
    def test_reads_each_section_with_the_sites_own_login_and_undoes_batch_escapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            bench = Path(tmp)
            (bench / "sites" / "a.localhost").mkdir(parents=True)
            (bench / "sites" / "a.localhost" / "site_config.json").write_text(json.dumps({"db_name": "_abc", "db_password": "pw"}))
            calls = []

            def run(argv, env, **kw):
                calls.append((argv, env["MYSQL_PWD"]))
                sql = argv[-1]
                if "Scheduled Job Log" in sql:
                    return subprocess.CompletedProcess(argv, 1, "", "ERROR 1146 (42S02): Table doesn't exist")
                if "Error Log" in sql:
                    return subprocess.CompletedProcess(argv, 0, "e1\t2026-12-01 10:00:00\tapi.x\tTraceback\\nKeyError: \\\\x\n", "")
                return subprocess.CompletedProcess(argv, 0, "", "")
            found = sites.health(str(bench), "a.localhost", run)
        self.assertEqual(found["errors"]["rows"], [{"name": "e1", "when": "2026-12-01 10:00:00", "method": "api.x",
                                                    "error": "Traceback\nKeyError: \\x"}])
        self.assertIn("doesn't exist", found["failed_jobs"]["error"])
        self.assertEqual(found["queries"]["rows"], [])
        self.assertTrue(all("-u_abc" in argv and pw == "pw" and "pw" not in argv for argv, pw in calls))
        self.assertIn("error", sites.health(str(bench), "missing.localhost"))

