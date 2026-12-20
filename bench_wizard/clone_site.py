"""Copy a site into a new site, in the same bench or another one, as Pilot's clone-site does: a fresh database
streamed from the source (no dump file on disk), its own database login, the source's encryption key, and copies of
its uploaded files. The copy starts with outgoing email muted and the scheduler paused.

Run as a script by plan steps, the MariaDB root password on standard input:
    python clone_site.py db    SRC_BENCH SRC_SITE DST_BENCH DST_SITE
    python clone_site.py files SRC_BENCH SRC_SITE DST_BENCH DST_SITE
    python clone_site.py undo  SRC_BENCH SRC_SITE DST_BENCH DST_SITE
It imports nothing from the wizard, since it runs as a file of its own."""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys

# site_config.json keys that belong to where the source runs, not to a copy of its data
NOT_COPIED = re.compile(r"^(db_|host_name$|domains$|ssl_|nginx_|limits$|backup_|scheduler_|maintenance_mode$|"
                        r"encryption_key$|admin_password$|mute_emails$|pause_scheduler$|monitor$)")
STATE = ".bench-wizard-clone.json"  # what `db` created, in the new site's folder, so `undo` removes only that


class CloneError(Exception):
    pass


def _json(path, default=None):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        if default is None:
            raise CloneError(f"cannot read {path}")
        return default


def site_config(bench, site):
    common = _json(os.path.join(bench, "sites", "common_site_config.json"), {})
    return common, _json(os.path.join(bench, "sites", site, "site_config.json"))


def login(bench, site):
    """(user, password, host, port, database) of a site's database."""
    common, config = site_config(bench, site)
    if (config.get("db_type") or common.get("db_type") or "mariadb") != "mariadb":
        raise CloneError("only MariaDB sites can be cloned here")
    return (config.get("db_user") or config["db_name"], config.get("db_password", ""),
            config.get("db_host") or common.get("db_host") or "127.0.0.1",
            str(config.get("db_port") or common.get("db_port") or 3306), config["db_name"])


def _client(name):
    found = shutil.which(name) or shutil.which({"mariadb": "mysql", "mariadb-dump": "mysqldump"}[name])
    if not found:
        raise CloneError(f"{name} was not found on PATH")
    return found


def _root(host, port, password, sql):
    result = subprocess.run([_client("mariadb"), "-uroot", "-h", host, "-P", port, "-e", sql],
                            env=dict(os.environ, MYSQL_PWD=password), capture_output=True, text=True,
                            stdin=subprocess.DEVNULL)
    if result.returncode != 0:
        raise CloneError(f"MariaDB refused: {result.stderr.strip().splitlines()[-1] if result.stderr.strip() else 'error'}")


def _site_dir(bench, site):
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", site):
        raise CloneError(f"cannot use the site name {site!r}")
    return os.path.join(bench, "sites", site)


def clone_db(src_bench, src_site, dst_bench, dst_site, root_password):
    src = login(src_bench, src_site)
    common, config = site_config(src_bench, src_site)
    dst_common = _json(os.path.join(dst_bench, "sites", "common_site_config.json"), {})
    target = _site_dir(dst_bench, dst_site)
    if os.path.lexists(target):
        raise CloneError(f"{dst_site} exists already in {dst_bench}")
    name = "_" + secrets.token_hex(8)
    password = secrets.token_urlsafe(18)
    host = dst_common.get("db_host") or "127.0.0.1"
    port = str(dst_common.get("db_port") or 3306)
    for sub in ("public/files", "private/files", "private/backups", "logs", "locks"):
        os.makedirs(os.path.join(target, sub), exist_ok=True)
    with open(os.path.join(target, STATE), "w") as fh:
        json.dump({"db_name": name, "host": host, "port": port}, fh)
    users = ", ".join(f"'{name}'@'{h}'" for h in ("localhost", "%"))
    _root(host, port, root_password,
          f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci; "
          + "".join(f"CREATE USER '{name}'@'{h}' IDENTIFIED BY '{password}'; " for h in ("localhost", "%"))
          + f"GRANT ALL PRIVILEGES ON `{name}`.* TO {users}; FLUSH PRIVILEGES;")
    with open(os.path.join(target, STATE), "w") as fh:
        json.dump({"db_name": name, "host": host, "port": port, "created": True}, fh)
    print(f"Created the database {name} and its login", flush=True)
    stream(src, (name, password, host, port, name))
    copied = {k: v for k, v in config.items() if not NOT_COPIED.search(k)}
    new = dict(copied, db_name=name, db_password=password, mute_emails=1, pause_scheduler=1)
    if config.get("db_user"):
        new["db_user"] = name
    if config.get("db_type"):
        new["db_type"] = config["db_type"]
    if config.get("encryption_key"):
        new["encryption_key"] = config["encryption_key"]  # encrypted passwords stay readable
    path = os.path.join(target, "site_config.json")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(new, fh, indent=1)
    os.remove(os.path.join(target, STATE))  # complete: no longer anything for `undo` to take back
    print(f"Wrote {dst_site}/site_config.json: email muted, scheduler paused, the source's encryption key", flush=True)


def stream(src, dst):
    """mariadb-dump of the source piped straight into the destination, each with its own login in its environment."""
    user, password, host, port, db = src
    dump = subprocess.Popen([_client("mariadb-dump"), f"-u{user}", "-h", host, "-P", port, "--single-transaction",
                             "--quick", "--skip-lock-tables", "--routines", "--triggers", "--hex-blob", db],
                            env=dict(os.environ, MYSQL_PWD=password), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL)
    duser, dpassword, dhost, dport, ddb = dst
    load = subprocess.Popen([_client("mariadb"), f"-u{duser}", "-h", dhost, "-P", dport, ddb],
                            env=dict(os.environ, MYSQL_PWD=dpassword), stdin=dump.stdout, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    dump.stdout.close()
    _, load_err = load.communicate()
    dump_err = dump.stderr.read()
    dump.wait()
    if dump.returncode != 0:
        raise CloneError(f"mariadb-dump failed: {dump_err.decode(errors='replace').strip()[-500:]}")
    if load.returncode != 0:
        raise CloneError(f"loading the copy failed: {load_err.decode(errors='replace').strip()[-500:]}")
    print(f"Copied the database of the source into {ddb}", flush=True)


def _copy_tree(src, dst):
    """Copy a folder of uploads; copy-on-write where the filesystem has it (APFS, Btrfs, XFS)."""
    if not os.path.isdir(src):
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.isdir(dst) and not os.listdir(dst):
        os.rmdir(dst)
    tries = [["cp", "-cRp", src, dst], ["cp", "-Rp", src, dst]] if sys.platform == "darwin" else \
        [["cp", "-a", "--reflink=auto", src, dst], ["cp", "-a", src, dst]]
    for argv in tries:
        if subprocess.run(argv, capture_output=True).returncode == 0:
            return
        shutil.rmtree(dst, ignore_errors=True)
    raise CloneError(f"cannot copy {src}")


def clone_files(src_bench, src_site, dst_bench, dst_site):
    source, target = _site_dir(src_bench, src_site), _site_dir(dst_bench, dst_site)
    for sub in ("public/files", "private/files"):
        _copy_tree(os.path.join(source, sub), os.path.join(target, sub))
        print(f"Copied {sub}", flush=True)


def undo(dst_bench, dst_site, root_password):
    """Remove what `db` made: the new database, its login and the new site's folder. Anything else is left."""
    target = _site_dir(dst_bench, dst_site)
    state = _json(os.path.join(target, STATE), {})
    name = state.get("db_name", "")
    if state.get("created") and re.fullmatch(r"_[0-9a-f]{16}", name):  # kept until its database is gone
        _root(state["host"], state["port"], root_password,
              f"DROP DATABASE IF EXISTS `{name}`; DROP USER IF EXISTS '{name}'@'localhost', '{name}'@'%';")
        print(f"Dropped the database {name} and its login", flush=True)
    if os.path.isdir(target) and os.path.exists(os.path.join(target, STATE)):
        shutil.rmtree(target)
        print(f"Removed the folder of {dst_site}", flush=True)


def main(argv):
    if len(argv) != 6 or argv[1] not in ("db", "files", "undo"):
        sys.exit(__doc__)
    what, src_bench, src_site, dst_bench, dst_site = argv[1:]
    password = sys.stdin.readline().rstrip("\n") if what != "files" else ""
    try:
        if what == "db":
            try:
                clone_db(src_bench, src_site, dst_bench, dst_site, password)
            except BaseException:
                try:
                    undo(dst_bench, dst_site, password)  # a half-made copy is removed before reporting
                except (CloneError, OSError) as cleanup:
                    print(f"Could not remove the half-made copy: {cleanup}", file=sys.stderr)
                raise
        elif what == "files":
            clone_files(src_bench, src_site, dst_bench, dst_site)
        else:
            undo(dst_bench, dst_site, password)
    except (CloneError, KeyError, OSError) as exc:
        sys.exit(f"{what}: {exc}")


if __name__ == "__main__":
    main(sys.argv)
