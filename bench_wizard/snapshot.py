"""What a site was before a migrate, so the migrate can be undone: the backup taken just before it and the commit
each app was on. Kept as sites/<site>/.bench-wizard/before-migrate.json, one per site, the newest only.

Run as a script by a plan step, right after `bench --site SITE backup --with-files`:
    python snapshot.py record BENCH_FOLDER SITE STARTED_AT
It imports nothing from the wizard, since it runs as a file of its own."""
import json
import os
import re
import subprocess
import sys
import time

NAME = "before-migrate.json"
DB = "-database.sql.gz"
HEADROOM = 500 * 1024 ** 2  # left free for the system after the backups, as Pilot keeps
GUESS = 50 * 1024 ** 2  # a site with no backup yet: its database is guessed at this


def path(folder, site):
    return os.path.join(folder, "sites", site, ".bench-wizard", NAME)


def _git(app_dir, *args):
    try:
        out = subprocess.run(["git", "-C", app_dir, *args], capture_output=True, text=True, timeout=30,
                             stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def app_commits(folder):
    """{app: {"branch", "commit"}} of every app clone in the bench."""
    apps_dir = os.path.join(folder, "apps")
    out = {}
    for name in sorted(os.listdir(apps_dir)) if os.path.isdir(apps_dir) else []:
        app_dir = os.path.join(apps_dir, name)
        if os.path.exists(os.path.join(app_dir, ".git")):
            commit = _git(app_dir, "rev-parse", "HEAD")
            if commit:
                out[name] = {"branch": _git(app_dir, "rev-parse", "--abbrev-ref", "HEAD"), "commit": commit}
    return out


def newest_backup(folder, site, since=0):
    """{"db", "public", "private"} of the site's newest backup taken at or after `since`; None if there is none."""
    backups = os.path.join(folder, "sites", site, "private", "backups")
    try:
        found = [os.path.join(backups, n) for n in os.listdir(backups) if n.endswith(DB)]
    except OSError:
        return None
    found = [f for f in found if os.path.getmtime(f) >= since - 1]
    if not found:
        return None
    db = max(found, key=os.path.getmtime)
    prefix = db[:-len(DB)]

    def first(*names):
        return next((prefix + n for n in names if os.path.isfile(prefix + n)), "")
    return {"db": db, "public": first("-files.tar", "-files.tgz"), "private": first("-private-files.tar", "-private-files.tgz")}


def record(folder, site, since):
    """Write the snapshot of `site` from the backup just taken; False if that backup cannot be found."""
    backup = newest_backup(folder, site, since)
    if backup is None:
        return False
    data = dict(backup, site=site, when=time.time(), apps=app_commits(folder))
    target = path(folder, site)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target + ".new", "w") as fh:
        json.dump(data, fh, indent=1)
    os.replace(target + ".new", target)
    return True


def read(folder, site):
    """The site's snapshot, with the apps whose commit has moved since, or None when there is none to undo with."""
    try:
        with open(path(folder, site)) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("db") or not os.path.isfile(data["db"]):
        return None  # its backup was deleted: nothing to restore from
    now = app_commits(folder)
    data["moved"] = sorted(name for name, was in (data.get("apps") or {}).items()
                           if name in now and now[name]["commit"] != was.get("commit"))
    return data


def _size(path_):
    total = 0
    for root, _, files in os.walk(path_):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def estimate(folder, sites):
    """Bytes the backups of `sites` (with their files) will take: each site's last backup, else its files and a
    guess for its database."""
    total = 0
    for site in sites:
        last = newest_backup(folder, site)
        if last:
            total += sum(os.path.getsize(p) for p in last.values() if p)
        else:
            site_dir = os.path.join(folder, "sites", site)
            total += GUESS + _size(os.path.join(site_dir, "public", "files")) + _size(os.path.join(site_dir, "private", "files"))
    return total


def disk_row(folder, sites, free):
    """A pre-flight row: is there room for the backups taken before a migrate, and 500 MB left after them?"""
    need = estimate(folder, sites)
    gb = lambda n: f"{n / 1024 ** 3:.1f} GB"
    ok = free >= need + HEADROOM
    n = len(sites)
    return {"ok": ok, "label": f"{gb(free)} free for the backup{'s' * (n != 1)} of {n} site{'s' * (n != 1)} "
                              f"(about {gb(need)}, and 0.5 GB kept free)" if ok else
            f"Not enough disk for the backup{'s' * (n != 1)} taken before the migrate: about {gb(need)} needed "
            f"plus 0.5 GB kept free, {gb(free)} free. Free some space (old backups in sites/*/private/backups), "
            "or untick Back up first"}


COMMIT = re.compile(r"[0-9a-f]{7,40}")


if __name__ == "__main__":
    if len(sys.argv) != 5 or sys.argv[1] != "record":
        sys.exit("usage: snapshot.py record BENCH_FOLDER SITE STARTED_AT")
    if not record(sys.argv[2], sys.argv[3], float(sys.argv[4])):
        sys.exit(f"the backup of {sys.argv[3]} just taken was not found in its private/backups folder, so the "
                 "migrate is not started: without it there is nothing to undo the migrate with")
    print(f"Kept the backup and every app's commit for Undo: {path(sys.argv[2], sys.argv[3])}")
