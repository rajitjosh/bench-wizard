import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bench_wizard import clone_site, planner

# Fake MariaDB clients: the root one logs its SQL, the dump prints a line, the loader keeps what it is fed.
MARIADB = '''#!/bin/sh
for a in "$@"; do case "$a" in -uroot) echo "root:$MYSQL_PWD:$*" >> "$LOG"; [ "$MYSQL_PWD" = rootpw ] || exit 1; exit 0;; esac; done
echo "load:$MYSQL_PWD:$*" >> "$LOG"; cat >> "$LOG"; [ -z "$FAIL_LOAD" ]
'''
DUMP = '''#!/bin/sh
echo "dump:$MYSQL_PWD:$*" >> "$LOG"; echo "INSERT INTO tabX VALUES (1);"
'''


class CloneSiteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name, text in (("mariadb", MARIADB), ("mariadb-dump", DUMP)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.log = self.root / "log.txt"
        self.src = self.root / "src"
        site = self.src / "sites" / "prod.localhost"
        (site / "public" / "files").mkdir(parents=True)
        (site / "private" / "files").mkdir(parents=True)
        (site / "public" / "files" / "logo.png").write_text("png")
        (site / "private" / "files" / "contract.pdf").write_text("pdf")
        (site / "site_config.json").write_text(json.dumps({
            "db_name": "_src", "db_password": "srcpw", "encryption_key": "KEY", "host_name": "https://erp.example.com",
            "developer_mode": 1, "limits": {"users": 5}}))
        self.dst = self.root / "dst"
        (self.dst / "sites").mkdir(parents=True)

    def run_step(self, step, **env):
        return subprocess.run(step.argv, cwd=step.cwd, input=step.input, capture_output=True, text=True,
                              env=dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", LOG=str(self.log), **env))

    def plan(self, **kw):
        return planner.plan_clone_site(str(self.src), "prod.localhost", str(self.dst), "uat.localhost", "rootpw",
                                       "admin", **kw)

    def test_copies_the_database_streamed_and_the_files_with_a_new_login(self):
        steps = self.plan()
        self.assertEqual([s.id for s in steps], ["clone-db", "clone-files", "sanitize", "migrate", "admin-password"])
        self.assertNotIn("rootpw", " ".join(steps[0].argv))  # on standard input only
        for step in steps[:2]:
            result = self.run_step(step)
            self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads((self.dst / "sites" / "uat.localhost" / "site_config.json").read_text())
        self.assertRegex(config["db_name"], r"^_[0-9a-f]{16}$")
        self.assertNotEqual(config["db_password"], "srcpw")
        self.assertEqual((config["encryption_key"], config["mute_emails"], config["pause_scheduler"]), ("KEY", 1, 1))
        self.assertEqual(config["developer_mode"], 1)
        self.assertNotIn("host_name", config)  # where the source runs is not copied
        self.assertNotIn("limits", config)
        log = self.log.read_text()
        self.assertIn(f"CREATE DATABASE `{config['db_name']}`", log)
        self.assertIn("dump:srcpw:-u_src", log)  # each side's password in its own environment
        self.assertIn(f"load:{config['db_password']}:-u{config['db_name']}", log)
        self.assertIn("INSERT INTO tabX", log)
        self.assertNotIn("srcpw", " ".join(steps[0].argv))
        new = self.dst / "sites" / "uat.localhost"
        self.assertEqual((new / "public" / "files" / "logo.png").read_text(), "png")
        self.assertEqual((new / "private" / "files" / "contract.pdf").read_text(), "pdf")
        self.assertFalse((new / clone_site.STATE).exists())
        self.assertEqual(oct(os.stat(new / "site_config.json").st_mode & 0o777), "0o600")
        # the same bench: no migrate, its code is the source's
        same = planner.plan_clone_site(str(self.src), "prod.localhost", str(self.src), "uat.localhost", "r", "a")
        self.assertNotIn("migrate", [s.id for s in same])

    def test_a_failed_copy_removes_its_database_and_folder(self):
        result = self.run_step(self.plan()[0], FAIL_LOAD="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("loading the copy failed", result.stderr)
        self.assertFalse((self.dst / "sites" / "uat.localhost").exists())
        self.assertIn("DROP DATABASE IF EXISTS", self.log.read_text())

    def test_refuses_an_existing_site_a_wrong_password_and_other_databases(self):
        (self.dst / "sites" / "uat.localhost").mkdir()
        result = self.run_step(self.plan()[0])
        self.assertIn("exists already", result.stderr)
        self.assertTrue((self.dst / "sites" / "uat.localhost").exists())  # someone else's: left alone
        os.rmdir(self.dst / "sites" / "uat.localhost")
        step = self.plan()[0]
        step.input = "wrong\n"
        result = self.run_step(step)
        self.assertIn("MariaDB refused", result.stderr)
        self.assertFalse((self.dst / "sites" / "uat.localhost").exists())
        config = self.src / "sites" / "prod.localhost" / "site_config.json"
        config.write_text(json.dumps({"db_name": "_src", "db_type": "postgres"}))
        self.assertIn("only MariaDB", self.run_step(self.plan()[0]).stderr)
        for bad in ({"root": ""}, {"admin": ""}, {"admin": "-x"}, {"new": "UAT site"}):
            with self.assertRaises(planner.PlanError):
                planner.plan_clone_site(str(self.src), "prod.localhost", str(self.dst), bad.get("new", "u.localhost"),
                                        bad.get("root", "r"), bad.get("admin", "a"))


if __name__ == "__main__":
    unittest.main()
