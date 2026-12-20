"""Production servers the wizard sets up and looks after over SSH.

The wizard stays on this machine: every step is `ssh` to the server running prod/setup.sh, sent on standard input
with `sudo -n bash -s -- PHASE`, so nothing is uploaded and no secret is on a command line. The list of servers is
kept in servers.json in the wizard's state folder; it holds no password, only how to reach each server and what it
runs. The MariaDB root password is made on the server and stays there, readable by root only."""
import json
import os
import re
import shlex
import subprocess
import sys
import time

from .planner import PlanError, Step

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prod", "setup.sh")
SETUP = ("preflight", "system", "firewall", "user", "mariadb", "tools", "bench", "site", "production", "tls",
         "backups", "health")
TITLES = {
    "preflight": "check the server: OS, memory, disk, ports, DNS",
    "system": "update the system; packages, swap, automatic security updates, wkhtmltopdf",
    "firewall": "firewall (SSH, HTTP, HTTPS only) and fail2ban",
    "user": "the frappe user",
    "mariadb": "MariaDB for Frappe, with a root password kept on the server",
    "tools": "uv, Python, bench, Node and yarn",
    "bench": "bench init, the apps, build",
    "site": "the site",
    "production": "nginx and supervisor (bench setup production)",
    "tls": "HTTPS from Let's Encrypt, renewing itself",
    "backups": "a backup of every site every 6 hours",
    "health": "check it answers",
    "status": "status", "restart": "restart the bench's processes", "update": "bench update, then restart",
    "backup": "back up every site, with files", "logs": "latest error logs", "renew": "renew the certificate",
}
MANAGE = ("status", "restart", "update", "backup", "logs", "renew")
HOST = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9-]{1,63}\.)*[A-Za-z0-9-]{1,63}$|^\d{1,3}(\.\d{1,3}){3}$|^[0-9a-fA-F:]+$")
DOMAIN = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
USER = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
EMAIL = re.compile(r"^[^@\s'\"\\]+@[^@\s'\"\\]+\.[^@\s'\"\\]+$")
APP = re.compile(r"^[a-z][a-z0-9_]*$")
REPO = re.compile(r"^(https://[A-Za-z0-9.-]+/[A-Za-z0-9._~/-]+|git@[A-Za-z0-9.-]+:[A-Za-z0-9._~/-]+)$")
BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def _path(state_root):
    return os.path.join(state_root, "servers.json")


def load(state_root):
    try:
        with open(_path(state_root)) as fh:
            found = json.load(fh)
        return found if isinstance(found, list) else []
    except (OSError, ValueError):
        return []


def save(state_root, servers):
    os.makedirs(state_root, exist_ok=True)
    tmp = _path(state_root) + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(servers, fh, indent=1)
    os.replace(tmp, _path(state_root))


def server_id(host, user):
    return re.sub(r"[^a-z0-9.-]+", "-", f"{user}-{host}".lower())


def clean(body, profiles, catalog_apps):
    """A server entry from the page's form, checked: every value goes into a command, so each must look as it should.
    `profiles` are the catalog's Frappe versions; `catalog_apps` its apps, for repos and branches."""
    host = str(body.get("host", "")).strip()
    user = str(body.get("user", "")).strip() or "ubuntu"
    port = int(body.get("port") or 22)
    key = os.path.expanduser(str(body.get("key", "")).strip())
    domain = str(body.get("domain", "")).strip().lower()
    email = str(body.get("email", "")).strip()
    version = str(body.get("version", ""))
    if not HOST.match(host):
        raise PlanError("give the server's address: a host name or IP")
    if not USER.match(user):
        raise PlanError("the SSH user may use lowercase letters, digits, - and _")
    if not 0 < port < 65536:
        raise PlanError("the SSH port must be 1 to 65535")
    if key and not os.path.isfile(key):
        raise PlanError(f"no key file at {key}")
    if not DOMAIN.match(domain):
        raise PlanError("give the site's domain, e.g. erp.example.com: it becomes the site's name")
    if not EMAIL.match(email):
        raise PlanError("give an email for Let's Encrypt: it warns there before a certificate expires")
    if version not in profiles or profiles[version].get("existing_only"):
        raise PlanError("pick a Frappe version from the catalog")
    apps = []
    for name in body.get("apps") or []:
        entry = catalog_apps.get(name)
        if name == "frappe":
            continue
        if not entry:
            raise PlanError(f"{name} is not in the app catalog")
        branch = (entry.get("branches") or {}).get(version)
        if not branch:
            raise PlanError(f"{name} has no branch for {profiles[version]['title']}")
        if entry.get("private"):
            raise PlanError(f"{name} is private: the server would need its own access to the repo")
        if not (APP.match(name) and REPO.match(entry["repo"]) and BRANCH.match(branch)):
            raise PlanError(f"cannot use {name}'s repo or branch in a command")
        apps.append({"name": name, "repo": entry["repo"], "branch": branch})
    return {"id": server_id(host, user), "name": str(body.get("name", "")).strip()[:60] or domain, "host": host,
            "user": user, "port": port, "key": key, "domain": domain, "email": email, "version": version,
            "python": profiles[version]["python"], "node": profiles[version]["node"],
            "frappe_branch": catalog_apps["frappe"]["branches"][version], "apps": apps, "added": int(time.time())}


def ssh_argv(server, remote):
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=15",
            "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=6", "-p", str(server["port"])]
    if server.get("key"):
        argv += ["-i", server["key"], "-o", "IdentitiesOnly=yes"]
    return argv + [f"{server['user']}@{server['host']}", remote]


def _env(server):
    apps = ";".join(f"{a['name']}|{a['repo']}|{a['branch']}" for a in server["apps"])
    values = {"DOMAIN": server["domain"], "EMAIL": server["email"], "BRANCH": server["frappe_branch"],
              "PY": server["python"], "NODE": server["node"], "APPS": apps, "SSH_PORT": str(server["port"])}
    return " ".join(f"{k}={shlex.quote(v)}" for k, v in values.items())


def script_text():
    with open(SCRIPT) as fh:
        return fh.read()


def phase_step(server, phase, secrets=None):
    """One phase as a step: the script and any secret travel on standard input, the rest as `env` values."""
    head = "".join(f"{k}={shlex.quote(v)}\n" for k, v in (secrets or {}).items())
    remote = f"sudo -n env {_env(server)} bash -s -- {phase}"
    return Step(phase, TITLES[phase], ssh_argv(server, remote), os.path.expanduser("~"), input=head + script_text())


def plan_setup(server, admin_password, phases=SETUP):
    if not admin_password or len(admin_password) < 8:
        raise PlanError("give the site's Administrator a password of 8 characters or more")
    return [phase_step(server, p, {"ADMIN_PASSWORD": admin_password} if p == "site" else None) for p in phases]


def plan_manage(server, op):
    if op not in MANAGE:
        raise PlanError(f"unknown action {op!r}")
    return [phase_step(server, op)]


FETCH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prod", "fetch.py")


def plan_download(server, into):
    """Back the site up now, then copy that backup to `into` on this machine."""
    remote = f"sudo -n env {_env(server)} bash -s -- latest-backup"
    ssh = ssh_argv(server, "")[:-1]
    return [phase_step(server, "backup"),
            Step("fetch", f"copy the newest backup of {server['domain']} here", [sys.executable, FETCH, json.dumps(ssh),
                                                                                remote, into],
                 os.path.expanduser("~"), input=script_text())]


def probe(server, run=subprocess.run):
    """Can the wizard reach the server, and run sudo there without a password? {ok, error} or {ok, os, memory_mb,
    disk_free_gb, sudo}."""
    remote = ("sh -c '. /etc/os-release; echo \"OS=$PRETTY_NAME\"; "
              "awk \"/MemTotal/ {print \\\"MEM=\\\" int(\\$2/1024)}\" /proc/meminfo; "
              "df -Pm / | awk \"NR==2 {print \\\"DISK=\\\" int(\\$4/1024)}\"; "
              "sudo -n true 2>/dev/null && echo SUDO=yes || echo SUDO=no'")
    try:
        result = run(ssh_argv(server, remote), capture_output=True, text=True, timeout=40, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "no answer within 40 seconds"}
    if result.returncode != 0:
        lines = [l for l in result.stderr.strip().splitlines() if not l.startswith("Warning: Permanently added")]
        return {"ok": False, "error": lines[-1] if lines else f"ssh exited with {result.returncode}"}
    found = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    sudo = found.get("SUDO") == "yes"
    return {"ok": sudo, "os": found.get("OS", ""), "memory_mb": int(found.get("MEM", 0) or 0),
            "disk_free_gb": int(found.get("DISK", 0) or 0), "sudo": sudo,
            "error": "" if sudo else f"{server['user']} cannot run sudo without a password there"}
