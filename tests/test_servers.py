import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from bench_wizard import catalog, planner, servers

ROOT = Path(__file__).resolve().parent.parent
CATALOG = catalog.load(ROOT / "catalog.json")
FORM = {"host": "203.0.113.10", "user": "ubuntu", "port": "22", "domain": "erp.example.com", "email": "ops@example.com",
        "version": "version-15", "apps": ["erpnext", "india_compliance"]}


def entry(**changes):
    return servers.clean(dict(FORM, **changes), CATALOG["frappe_versions"], CATALOG["apps"])


class CleanTest(unittest.TestCase):
    def test_a_server_is_kept_with_what_reaches_it_and_what_it_runs(self):
        found = entry()
        self.assertEqual(found["id"], "ubuntu-203.0.113.10")
        self.assertEqual((found["python"], found["node"], found["frappe_branch"]), ("3.11", "18", "version-15"))
        self.assertEqual([a["name"] for a in found["apps"]], ["erpnext", "india_compliance"])
        self.assertEqual(found["apps"][0]["branch"], "version-15")
        self.assertNotIn("password", json.dumps(found).lower())

    def test_anything_that_would_not_be_safe_in_a_command_is_refused(self):
        for bad in ({"host": "a b"}, {"host": "x;reboot"}, {"user": "Ubuntu$(id)"}, {"port": "70000"},
                    {"domain": "localhost"}, {"domain": "erp.example.com; rm -rf /"}, {"email": "x"},
                    {"email": "a'@b.c"}, {"version": "version-99"}, {"key": "/no/such/key"},
                    {"apps": ["no_such_app"]}):
            with self.subTest(bad=bad), self.assertRaises(planner.PlanError):
                entry(**bad)


class PlanTest(unittest.TestCase):
    def test_setup_runs_each_phase_over_ssh_with_the_script_on_standard_input(self):
        server = entry(key=__file__)
        steps = servers.plan_setup(server, "s3cret-pass")
        self.assertEqual([s.id for s in steps], list(servers.SETUP))
        argv = steps[0].argv
        self.assertEqual(argv[:1], ["ssh"])
        self.assertIn("BatchMode=yes", argv)
        self.assertIn("StrictHostKeyChecking=accept-new", argv)
        self.assertEqual(argv[argv.index("-i") + 1], __file__)
        self.assertEqual(argv[-2], "ubuntu@203.0.113.10")
        self.assertTrue(argv[-1].startswith("sudo -n env DOMAIN=erp.example.com "))
        self.assertTrue(argv[-1].endswith("bash -s -- preflight"))
        self.assertIn("APPS='erpnext|https://github.com/frappe/erpnext.git|version-15;india_compliance|", argv[-1])
        site = steps[servers.SETUP.index("site")]
        self.assertTrue(site.input.startswith("ADMIN_PASSWORD=s3cret-pass\n#!/usr/bin/env bash"))
        for step in steps:
            self.assertNotIn("s3cret", " ".join(step.argv))  # never on a command line
            self.assertTrue(step.input.endswith(servers.script_text()))
            if step is not site:
                self.assertNotIn("s3cret", step.input)
        quoted = servers.plan_setup(server, "it's $HOME")[servers.SETUP.index("site")].input.splitlines()[0]
        self.assertEqual(subprocess.run(["bash", "-c", quoted + '\nprintf %s "$ADMIN_PASSWORD"'], capture_output=True,
                                        text=True).stdout, "it's $HOME")
        self.assertEqual([s.id for s in servers.plan_setup(server, "s3cret-pass", servers.SETUP[7:])][0], "site")
        with self.assertRaises(planner.PlanError):
            servers.plan_setup(server, "short")

    def test_every_phase_the_wizard_names_is_one_the_script_has(self):
        text = servers.script_text()
        listed = re.search(r"\n  ([a-z|-]+)\)\n    \"phase_\$PHASE\"", text).group(1).split("|")
        self.assertEqual(set(servers.SETUP) | set(servers.MANAGE), set(listed))
        for phase in listed:
            self.assertIn(f"phase_{phase}() {{", text)
        self.assertEqual(subprocess.run(["bash", "-n", servers.SCRIPT]).returncode, 0)
        with self.assertRaises(planner.PlanError):
            servers.plan_manage(entry(), "reboot")

    def test_the_newest_backup_is_streamed_back_through_ssh(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            remote = tmp / "remote"
            remote.mkdir()
            (remote / "x-database.sql.gz").write_bytes(b"db" * 1000)
            (remote / "x-files.tar").write_bytes(b"files")
            (tmp / "bin").mkdir()
            # a fake ssh: runs the remote command here, answering setup.sh's latest-backup with the files above
            (tmp / "bin" / "ssh").write_text(f'''#!/bin/sh
for last; do :; done
case "$last" in
  *latest-backup*) cat > /dev/null; printf 'BACKUP {remote}/x-database.sql.gz\\nBACKUP {remote}/x-files.tar\\n' ;;
  "sudo -n cat -- "*) eval "${{last#sudo -n }}" ;;
  *) exit 9 ;;
esac
''')
            (tmp / "bin" / "ssh").chmod(0o755)
            into = tmp / "local" / "erp.example.com"
            backup, fetch = servers.plan_download(entry(), str(into))
            self.assertEqual(backup.id, "backup")
            env = dict(os.environ, PATH=f"{tmp / 'bin'}:{os.environ['PATH']}")
            result = subprocess.run(fetch.argv, input=fetch.input, capture_output=True, text=True, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((into / "x-database.sql.gz").read_bytes(), b"db" * 1000)
            self.assertEqual((into / "x-files.tar").read_bytes(), b"files")

    def test_probe_reads_the_server_and_says_why_it_cannot(self):
        ok = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "OS=Ubuntu 24.04 LTS\nMEM=3900\nDISK=60\nSUDO=yes\n", "")
        self.assertEqual(servers.probe(entry(), ok), {"ok": True, "os": "Ubuntu 24.04 LTS", "memory_mb": 3900,
                                                      "disk_free_gb": 60, "sudo": True, "error": ""})
        nosudo = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "OS=Debian\nMEM=2000\nDISK=10\nSUDO=no\n", "")
        self.assertIn("cannot run sudo", servers.probe(entry(), nosudo)["error"])
        denied = lambda argv, **kw: subprocess.CompletedProcess(argv, 255, "", "ubuntu@203.0.113.10: Permission denied (publickey).\n")
        self.assertEqual(servers.probe(entry(), denied)["error"], "ubuntu@203.0.113.10: Permission denied (publickey).")


if __name__ == "__main__":
    unittest.main()
