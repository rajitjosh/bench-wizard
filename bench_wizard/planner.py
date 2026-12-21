"""Turn the wizard's answers into the ordered list of commands to run."""
import os
import re
import shlex
import sys
from dataclasses import dataclass

from .existing import unfinished_dir

MASK = "••••"

# What a restored production copy must not repeat: queued mail, mailbox pulls, webhooks, SMS and Slack alerts.
# The tables, fields and Email Queue statuses are the same in Frappe v13 to v16.
SANITIZE_SQL = (
    "SET SQL_SAFE_UPDATES=0; "  # `bench mariadb` starts the client with --safe-updates, which refuses these
    "UPDATE `tabEmail Queue` SET status='Error', error='Held back by Bench Wizard: site restored from a backup' "
    "WHERE status IN ('Not Sent','Partially Sent','Sending'); "
    "UPDATE `tabEmail Account` SET enable_incoming=0; "
    "UPDATE `tabWebhook` SET enabled=0; "
    "UPDATE `tabNotification` SET enabled=0 WHERE channel IN ('Slack','SMS');"
)
# `bench mariadb -e` exists from v15 on; every version hands the client its stdin, so the SQL is piped in.
PIPE_SQL = 'sql=$1; shift; printf "%s\\n" "$sql" | "$@"'


class PlanError(ValueError):
    pass


@dataclass
class Step:
    id: str
    title: str
    argv: list
    cwd: str
    secret_args: tuple = ()
    cleanup: list = None
    cleanup_secret_args: tuple = ()
    cleanup_required: bool = False
    retry_argv: list = None
    cleanup_optin: bool = False  # its cleanup deletes data, so the Retry screen leaves it unticked
    input: str = None  # written to the command's standard input (and its cleanup's): secrets kept off its arguments

    def display(self, argv=None, secret_args=None):
        """The command as a shell line, with secret arguments masked."""
        if argv is None:
            argv, secret_args = self.argv, self.secret_args
        secret_args = secret_args or ()
        return " ".join(MASK if i in secret_args else shlex.quote(a) for i, a in enumerate(argv))


# Frappe saves an app as installed before its after_install hooks and fixtures run, so after a failed install-app
# the app looks installed and running it again does nothing. This marker is removed only when install-app succeeds;
# while it is there the wizard treats the app as not installed, and installs it again with --force.
MARKED = 'm=$1; shift; mkdir -p "${m%/*}" && : > "$m" && "$@" && rm -f "$m"'


def _install(app, folder, site):
    name, site = _site_name(app["name"]), _site_name(site)
    marked = ["sh", "-c", MARKED, "sh", os.path.join(unfinished_dir(folder, site), name),
              "bench", "--site", site, "install-app", name]
    return Step(f"install-{name}", f"install-app {name}", marked + (["--force"] if app.get("force") else []), folder,
                retry_argv=marked + ["--force"], cleanup_optin=True,
                cleanup=["bench", "--site", site, "uninstall-app", name, "--yes", "--force"])


def _secret_after(argv, *flags):
    return tuple(i + 1 for i, arg in enumerate(argv) if arg in flags)


def _get_app(app, folder):
    tail = ["--branch", app["branch"], app["repo"]]
    return Step(f"get-{app['name']}", f"get-app {app['name']}", ["bench", "get-app", "--skip-assets"] + tail,
                folder, retry_argv=["bench", "get-app", "--overwrite", "--skip-assets"] + tail)


def _nvmrc(node, folder):
    return Step("nvmrc", f"write .nvmrc (Node {node})", ["sh", "-c", 'printf "%s\\n" "$1" > .nvmrc', "sh", node],
                folder)


def _site_name(site):
    # The site is a folder the bench already has (the server checks); it only must not read as an option.
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", site):
        raise PlanError(f"cannot use the site name {site!r}")
    return site


SNAPSHOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "snapshot.py")
# Back a site up, then note that backup and every app's commit, so the migrate after it can be undone (snapshot.py).
BACKUP_KEPT = 's=$(date +%s); bench --site "$1" backup --with-files && "$2" "$3" record "$PWD" "$1" "$s"'


def backup_kept(folder, site, then_migrate=False):
    """Back `site` up and keep that backup for Undo; with `then_migrate`, migrate it in the same step."""
    site = _site_name(site)
    script = BACKUP_KEPT + (' && bench --site "$1" migrate' if then_migrate else "")
    argv = ["sh", "-c", script, "sh", site, sys.executable, SNAPSHOT]
    if then_migrate:
        return Step(f"migrate-{site}", f"back up and migrate {site}", argv, folder)
    return Step(f"backup-{site}", f"back up {site}", argv, folder)


def plan_migrate(answers):
    """`bench migrate` for each site of an existing bench; the runner runs these side by side.

    With `backup`, each site is backed up first, in the same step, so its migrate waits for its own backup, and that
    backup is kept for Undo.
    """
    if answers.get("backup"):
        return [backup_kept(answers["folder"], site, then_migrate=True) for site in answers["sites"]]
    return [Step(f"migrate-{site}", f"migrate {site}", ["bench", "--site", _site_name(site), "migrate"],
                 answers["folder"]) for site in answers["sites"]]


def plan_backup(folder, sites):
    return [Step(f"backup-{site}", f"back up {site}", ["bench", "--site", _site_name(site), "backup", "--with-files"],
                 folder) for site in sites]


def plan_drop(folder, site, root_password):
    """Drop a site. bench backs it up first and moves its folder to archived_sites, so it can be restored."""
    if not root_password:
        raise PlanError("the MariaDB root password is required to drop a site")
    argv = ["bench", "drop-site", _site_name(site), "--db-root-password", root_password]
    return [Step("drop-site", f"drop-site {site}", argv, folder, _secret_after(argv, "--db-root-password"))]


def plan_uninstall(folder, site, app):
    """Remove an app from one site; bench backs the site up first. The app stays in the bench."""
    return [Step(f"uninstall-{app}", f"uninstall-app {app} from {site}",
                 ["bench", "--site", _site_name(site), "uninstall-app", _site_name(app), "--yes"], folder)]


def plan_reinstall(folder, site, app):
    """Finish an install-app that failed after Frappe had saved the app as installed: run it again with --force."""
    return [_install({"name": app, "force": True}, folder, site)]


CLONE_SITE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "clone_site.py")


def plan_clone_site(src_bench, src_site, dst_bench, dst_site, root_password, admin_password, sanitize=True):
    """Copy a site into a new one in `dst_bench` (which may be `src_bench`): a fresh database streamed from the source,
    its files, the safety switches, then migrate when the code it lands on may differ, and a new Administrator
    password. The root password goes on standard input, never on a command line."""
    src_site, dst_site = _site_name(src_site), _site_name(dst_site)
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", dst_site):
        raise PlanError("site name may use lowercase letters, digits, dots and hyphens")
    if not root_password:
        raise PlanError("the MariaDB root password is required to create the copy's database")
    if not admin_password or admin_password.startswith("-"):
        raise PlanError('give the copy an Administrator password (not starting with "-")')
    args = [src_bench, src_site, dst_bench, dst_site]
    script = lambda what: [sys.executable, CLONE_SITE, what] + args
    on_site = ["bench", "--site", dst_site]
    steps = [Step("clone-db", f"copy the database of {src_site} into {dst_site}", script("db"), dst_bench,
                  cleanup=script("undo"), cleanup_required=True, input=root_password + "\n"),
             Step("clone-files", f"copy the files of {src_site}", script("files"), dst_bench)]
    if sanitize:
        steps.append(Step("sanitize", "hold back queued email, webhooks and alerts",
                          ["sh", "-c", PIPE_SQL, "sh", SANITIZE_SQL] + on_site + ["mariadb"], dst_bench))
    if os.path.realpath(src_bench) != os.path.realpath(dst_bench):  # other code: its schema may be newer
        steps.append(Step("migrate", f"migrate {dst_site}", on_site + ["migrate"], dst_bench))
    argv = on_site + ["set-admin-password", admin_password]
    steps.append(Step("admin-password", "set Administrator password", argv, dst_bench, (len(argv) - 1,)))
    return steps


def plan_clone_bench(src, dst, python, ports, node, latest=False):
    """A new bench with the apps of `src`, as Pilot's clone-bench does, using bench's own `init --clone-from`: each app
    is copied as it is, uncommitted work included, or with `latest` reset to its last commit and pulled from its
    remote. Its own Python environment, ports of its own, the same Node, then a build. No sites: clone those after."""
    if not os.path.isabs(dst) or any(ch.isspace() for ch in dst):
        raise PlanError("the new bench folder must be an absolute path without spaces")
    if not re.fullmatch(r"\d+\.\d+", python or ""):
        raise PlanError(f"cannot use Python {python!r}")
    init = ["bench", "init", dst, "--clone-from", src, "--python", f"python{python}", "--skip-assets"]
    if not latest:
        init.append("--clone-without-update")
    steps = [Step("init", f"bench init, copying the apps of {os.path.basename(src)}", init, "/",
                  cleanup=["rm", "-rf", dst], cleanup_required=True)]
    steps += plan_ports(dst, ports)
    if node:
        steps.append(_nvmrc(node, dst))
    return steps + [Step("build", "bench build", ["bench", "build"], dst)]


APPS_TXT_ADD = 'grep -qx "$1" sites/apps.txt 2>/dev/null || { [ -s sites/apps.txt ] && [ -n "$(tail -c1 sites/apps.txt)" ] && echo >> sites/apps.txt; echo "$1" >> sites/apps.txt; }'
APPS_TXT_DROP = 'grep -vx "$1" sites/apps.txt > sites/apps.txt.tmp; mv sites/apps.txt.tmp sites/apps.txt'


def plan_link_app(folder, source, name, sites=(), node=False):
    """Develop an app from your own clone of it: `apps/NAME` becomes a link to that folder, so an edit there is what
    the bench runs, then it is installed into the bench's environment in editable mode, built, and installed on
    `sites`. Nothing of the clone is copied or changed. Undone by removing the link and its apps.txt line."""
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name or ""):
        raise PlanError(f"cannot use the app name {name!r}")
    if not os.path.isabs(source):
        raise PlanError("give the app's folder as an absolute path")
    link = os.path.join("apps", name)
    steps = [Step("link", f"link apps/{name} to {source}", ["ln", "-s", source, link], folder,
                  cleanup=["rm", "-f", link], cleanup_required=True),
             Step("apps-txt", f"add {name} to sites/apps.txt", ["sh", "-c", APPS_TXT_ADD, "sh", name], folder,
                  cleanup=["sh", "-c", APPS_TXT_DROP, "sh", name], cleanup_required=True),
             Step("pip", f"install {name} into the bench's environment, editable",
                  [os.path.join("env", "bin", "python"), "-m", "pip", "install", "--quiet", "--editable", link], folder)]
    if node:
        steps.append(Step("node", f"install {name}'s Node packages", ["bench", "setup", "requirements", "--node", name],
                          folder))
    steps.append(Step("build", f"build {name}", ["bench", "build", "--app", name], folder))
    for site in sites:
        site = _site_name(site)
        steps.append(Step(f"install-{site}", f"install {name} on {site}", ["bench", "--site", site, "install-app", name],
                          folder))
        steps.append(Step(f"dev-{site}", f"developer mode on {site}",
                          ["bench", "--site", site, "set-config", "developer_mode", "1"], folder))
    return steps


def plan_skip_patch(folder, site, patch):
    """Mark the patch a migrate failed in as done, as Frappe 16's bypass-patch does (on every version), then migrate
    again. The patch is passed as a Python literal: `bench execute` evaluates --args."""
    site = _site_name(site)
    if not patch or patch.startswith("-") or "\n" in patch or len(patch) > 300:
        raise PlanError(f"cannot skip the patch {patch!r}")
    return [Step("skip-patch", f"mark {patch} as done", ["bench", "--site", site, "execute",
                                                          "frappe.modules.patch_handler.update_patch_log",
                                                          "--args", repr([patch])], folder),
            Step("migrate", f"migrate {site}", ["bench", "--site", site, "migrate"], folder)]


COMMIT = re.compile(r"[0-9a-f]{7,40}")


def plan_undo_migrate(folder, site, snap, root_password, reverts=()):
    """Put a site back as it was before a migrate: its database and files from the backup taken just before, and with
    `reverts` ({"name", "branch", "commit"}) those apps back on the commits they were on, with git reset --keep,
    which refuses rather than lose uncommitted work. The newer commits stay on the remote to pull again."""
    site = _site_name(site)
    if not root_password:
        raise PlanError("the MariaDB root password is required to restore the database")
    steps = []
    for app in reverts:
        name, branch, commit = _site_name(app["name"]), _branch_name(app["branch"]), app["commit"]
        if not COMMIT.fullmatch(commit or ""):
            raise PlanError(f"cannot go back to the commit {commit!r}")
        steps.append(Step(f"revert-{name}", f"move {name} back to {branch} at {commit[:10]}",
                          ["sh", "-c", 'git checkout -q "$1" -- && git reset --keep "$2"', "sh", branch, commit],
                          os.path.join(folder, "apps", name)))
    if reverts:
        steps.append(Step("requirements", "bench setup requirements", ["bench", "setup", "requirements"], folder))
    argv = ["bench", "--site", site, "restore", snap["db"], "--db-root-password", root_password, "--force"]
    for flag, key in (("--with-public-files", "public"), ("--with-private-files", "private")):
        if snap.get(key):
            argv += [flag, snap[key]]
    steps += [Step("restore", f"restore {site} from {os.path.basename(snap['db'])}", argv, folder,
                   _secret_after(argv, "--db-root-password")),
              Step("clear-cache", "clear-cache", ["bench", "--site", site, "clear-cache"], folder)]
    if reverts:
        steps.append(Step("build", "bench build", ["bench", "build"], folder))
    return steps


def _branch_name(branch):
    # Branch names may hold "/" (feature/x); none may read as an option or climb out with "..".
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./+-]*", branch or "") or ".." in branch or branch.endswith((".lock", "/")):
        raise PlanError(f"cannot use the branch name {branch!r}")
    return branch


# Fetch one branch. get-app clones one branch: the remote is told to follow this one too (or the checkout cannot track
# it, and bench update would not pull it), and a shallow clone stays shallow instead of downloading the whole history.
FETCH_ONE = ('git config --get-all "remote.$1.fetch" | grep -qxF -e "+refs/heads/*:refs/remotes/$1/*" '
             '-e "+refs/heads/$2:refs/remotes/$1/$2" || git remote set-branches --add "$1" "$2" || exit 1; '
             'd=; [ -f "$(git rev-parse --git-dir)/shallow" ] && d=--depth=1; '
             'exec git fetch $d "$1" "+refs/heads/$2:refs/remotes/$1/$2"')


def switch_steps(folder, app, branch, remote=None, stash=False):
    """Move an app to another branch with git itself, never `checkout -f` (which is what bench switch-to-branch
    does, throwing away uncommitted work). `remote` names the remote when the branch is not local yet."""
    app, branch = _site_name(app), _branch_name(branch)
    app_dir = os.path.join(folder, "apps", app)
    steps = [Step(f"stash-{app}", f"stash {app}'s local changes",
                  ["git", "stash", "push", "-m", f"bench-wizard: before switching to {branch}"], app_dir)] if stash else []
    if remote:
        remote = _site_name(remote)
        steps += [Step(f"fetch-{app}", f"fetch {branch} of {app}", ["sh", "-c", FETCH_ONE, "sh", remote, branch], app_dir),
                  Step(f"switch-{app}", f"switch {app} to {branch}",
                       ["git", "checkout", "-b", branch, "--track", f"{remote}/{branch}"], app_dir)]
    else:
        steps.append(Step(f"switch-{app}", f"switch {app} to {branch}", ["git", "checkout", branch, "--"], app_dir))
    return steps


def plan_app_update(folder, app, branch=None, remote=None, stash=False, migrate=True, backup_sites=()):
    """Pull an app's new commits, or move it to another branch, then bring the bench up to it. `backup_sites` are
    backed up first, with the commits from before, so the migrate can be undone."""
    app = _site_name(app)
    first = [backup_kept(folder, site) for site in backup_sites] if migrate else []
    first += (switch_steps(folder, app, branch, remote, stash) if branch else
              [Step("pull", f"pull {app}", ["bench", "update", "--pull", "--apps", app], folder)])
    return first + [Step("requirements", "bench setup requirements", ["bench", "setup", "requirements"], folder)] + (
        [Step("migrate", "migrate every site", ["bench", "--site", "all", "migrate"], folder)] if migrate else []) + [
        Step("build", f"build {app}", ["bench", "build", "--app", app], folder)]


def plan_bench_upgrade(folder, sites, moves, new_apps, python=None, node=None):
    """Move every app of a bench to another Frappe version, in place: back the sites up, switch the apps, give the
    bench a new Python environment if it needs one, add apps the new branches require, then requirements, migrate
    and build. `moves` are {"name", "branch", "remote", "stash"}; `python` ("3.14") rebuilds env/ with it.
    Each site's backup is kept with the commits from before, so the upgrade's migrate can be undone."""
    steps = [backup_kept(folder, site) for site in sites]
    for move in moves:
        steps += switch_steps(folder, move["name"], move["branch"], move.get("remote"), move.get("stash"))
    if python:
        if not re.fullmatch(r"\d+\.\d+", python):
            raise PlanError(f"cannot use Python {python!r}")
        old = "env-before-upgrade"  # kept, so going back is: rm -rf env && mv env-before-upgrade env
        steps += [Step("env-aside", f"keep the old Python environment as {old}",
                       ["sh", "-c", 'if [ -e "$1" ]; then echo "$1 exists: remove it or rename it first" >&2; exit 1; fi; '
                                    'mv env "$1"', "sh", old], folder),
                  Step("env", f"new Python {python} environment", ["bench", "setup", "env", "--python", f"python{python}"],
                       folder)]
    if node:
        steps.append(_nvmrc(node, folder))
    steps += [_get_app(app, folder) for app in new_apps]
    steps.append(Step("requirements", "bench setup requirements", ["bench", "setup", "requirements"], folder))
    if sites:  # bench refuses `--site all` on a bench that has none
        steps.append(Step("migrate", "migrate every site", ["bench", "--site", "all", "migrate"], folder))
    return steps + [Step("build", "build every app's assets", ["bench", "build"], folder)]


# A cached copy of one branch: cloned the first time, moved to the branch's newest commit after that.
FETCH_TREE = ('if [ -d "$3/.git" ]; then git -C "$3" fetch -q --depth 1 origin "$2" && exec git -C "$3" checkout -q -f FETCH_HEAD; '
              'fi; mkdir -p "$(dirname "$3")" && exec git clone -q --depth 1 --branch "$2" -- "$1" "$3"')
# Claude's review is kept only when it finished, so a stopped run never leaves half a report. A failed review (e.g.
# Claude Code signed out) does not fail the step: the scanner's report is saved and the next apps are still scanned.
KEEP_REVIEW = ('out=$1; shift; "$@" > "$out.part"; rc=$?; cat "$out.part"; if [ $rc -eq 0 ]; then mv "$out.part" "$out"; '
               'else rm -f "$out.part"; echo "Claude did not finish its review (exit $rc), so none is kept. '
               'The scanner\'s report is saved."; fi')


def plan_upgrade_report(folder, trees, scans, scanner, claude=None, plugin=None):
    """What custom apps must change for another Frappe version. `trees` are (name, repo, branch, path) of the target
    versions; each scan is {"app", "out", "rules", "sources", "targets", "prompt"}, sources and targets being
    (name, path). With `claude` (its path), Claude reviews the scanner's findings with read-only tools."""
    steps = [Step(f"tree-{name}", f"fetch {name} {branch} to compare with", ["sh", "-c", FETCH_TREE, "sh", repo,
                                                                             _branch_name(branch), path], folder)
             for name, repo, branch, path in trees]
    for scan in scans:
        app = _site_name(scan["app"])
        app_dir, out = os.path.join(folder, "apps", app), scan["out"]
        argv = [sys.executable, scanner, "--app", app_dir, "--rules", scan["rules"], "--out", out]
        argv += [a for name, path in scan["sources"] for a in ("--source", f"{name}={path}")]
        argv += [a for name, path in scan["targets"] for a in ("--target", f"{name}={path}")]
        steps.append(Step(f"scan-{app}", f"scan {app}",
                          ["sh", "-c", 'rm -f "$1/claude.md"; shift; exec "$@"', "sh", out] + argv, folder))
        if claude:
            dirs = [out] + [path for _, path in scan["sources"] + scan["targets"]]
            review = [claude, "-p", scan["prompt"], "--plugin-dir", plugin, "--restricted", "--strict-mcp-config",
                      "--allowed-tools", "Read", "Grep", "Glob", "Skill", "--no-session-persistence"]
            review += [a for d in dirs for a in ("--add-dir", d)]
            steps.append(Step(f"review-{app}", f"Claude reviews {app}",
                              ["sh", "-c", KEEP_REVIEW, "sh", os.path.join(out, "claude.md")] + review, app_dir))
    return steps


def plan_download(folder, domain, links):
    """Download a Frappe Cloud backup's files into fc-backups/<domain>/ of the bench, under their own names."""
    target = os.path.join(folder, "fc-backups", _site_name(domain))
    steps = [Step("fc-folder", "make the download folder", ["mkdir", "-p", target], folder)]
    for kind, (name, url) in links.items():
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or not url.startswith("https://"):
            raise PlanError("Frappe Cloud sent a download this wizard will not fetch")
        argv = ["curl", "-fsSL", "--retry", "3", "-w", "%{size_download} bytes in %{time_total} s\\n",
                "-o", os.path.join(target, name), url]
        # the link is signed, so it is a credential while it lasts
        steps.append(Step(f"download-{kind}", f"download {name}", argv, folder, (len(argv) - 1,)))
    return steps


PROCFILE_PORT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "procfile_port.py")
PORT_KEYS = ("webserver_port", "socketio_port", "file_watcher_port", "redis_cache", "redis_queue")


def plan_ports(folder, ports):
    """Move a bench to new ports: its common config, its Redis config files and its Procfile's web port.

    They take effect the next time the bench is started.
    """
    values = [ports.get(key) for key in PORT_KEYS]
    if not all(isinstance(v, int) and not isinstance(v, bool) and 1024 <= v <= 65535 for v in values):
        raise PlanError("every port must be a number from 1024 to 65535")
    if len(set(values)) != len(values):
        raise PlanError("a bench needs a different port for each service")
    argv = ["bench", "config", "set-common-config"]
    for key in PORT_KEYS[:3]:
        argv += ["-c", key, str(ports[key])]
    # set-common-config reads each value as a Python literal, so a URL goes in quoted; redis_socketio
    # follows redis_cache, as bench itself keeps it.
    for key, port in (("redis_cache", ports["redis_cache"]), ("redis_queue", ports["redis_queue"]),
                      ("redis_socketio", ports["redis_cache"])):
        argv += ["-c", key, repr(f"redis://127.0.0.1:{port}")]
    return [Step("ports", "set ports in common_site_config.json", argv, folder),
            Step("setup-redis", "bench setup redis", ["bench", "setup", "redis"], folder),
            Step("procfile", f"web port {ports['webserver_port']} in Procfile",
                 [sys.executable, PROCFILE_PORT, str(ports["webserver_port"])], folder)]


def plan_build(folder):
    return [Step("build", "bench build", ["bench", "build"], folder)]


def plan_existing(answers):
    """Add apps to a site of a bench that already exists, then rebuild the assets.

    Apps marked `on_bench` are in the bench already and are only installed on the site; apps marked `force` had an
    install that did not finish. Only an install step has a cleanup (uninstall-app), and it runs only when ticked.
    """
    folder, site = answers["folder"], _site_name(answers["site"])
    on_site = ["bench", "--site", site]
    steps = [_nvmrc(answers["node"], folder)] if answers.get("write_nvmrc") else []
    steps += [_get_app(app, folder) for app in answers["apps"] if not app.get("on_bench")]
    if len(steps) > bool(answers.get("write_nvmrc")):
        # A running bench's Redis still holds the app -> modules map from before get-app; without
        # this, install-app syncs none of the new app's doctypes and its after_install fails.
        steps.append(Step("clear-cache", "clear-cache", on_site + ["clear-cache"], folder))
    steps += [_install(app, folder, site) for app in answers["apps"]]
    steps.append(Step("build", "bench build", ["bench", "build"], folder))
    return steps


def plan(answers, catalog):
    """Set up a new bench and site, or with `existing` only a new site in that bench.

    In an existing bench, apps marked `on_bench` are not fetched, and its default site and
    developer mode are left alone.
    """
    existing = answers.get("existing")
    version = answers.get("version")
    profile = catalog["frappe_versions"].get(version)
    if profile is None:
        raise PlanError(f"unknown Frappe version: {version}")
    for key, label in (("folder", "bench folder"), ("site", "site name"),
                       ("admin_password", "Administrator password")):
        if not answers.get(key):
            raise PlanError(f"{label} is required")
    folder, site = answers["folder"], answers["site"]
    if not os.path.isabs(folder):
        raise PlanError("bench folder must be an absolute path")
    if any(ch.isspace() for ch in folder):
        raise PlanError("bench folder path must not contain spaces; bench cannot work in such a folder")
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", site):
        raise PlanError("site name may use lowercase letters, digits, dots and hyphens")
    if answers.get("db_name") and not re.fullmatch(r"[A-Za-z0-9_]+", answers["db_name"]):
        raise PlanError("database name may use letters, digits and underscores")
    root_pw, admin_pw = answers.get("mariadb_root_password", ""), answers["admin_password"]
    apps = [a for a in answers.get("apps", []) if a["name"] != "frappe"]
    restore = answers.get("restore")
    if restore and not restore.get("sql"):
        raise PlanError("database backup path is required to restore")
    # These are passed to bench as bare arguments; a leading "-" would be read as an option.
    bare = [("Administrator password", admin_pw)]
    if restore:
        bare += [("database backup path", restore["sql"]), ("source site encryption key", restore.get("site_key"))]
    for label, value in bare:
        if value and value.startswith("-"):
            raise PlanError(f'{label} must not start with "-"')
    on_site = ["bench", "--site", site]
    steps = []

    def add(id, title, argv, secrets=(), **extra):
        steps.append(Step(id, title, argv, extra.pop("cwd", folder), secrets, **extra))

    def install(app):
        steps.append(_install(app, folder, site))

    if not existing:
        add("init", "bench init",
            ["bench", "init", folder, "--frappe-branch", version, "--python", f"python{profile['python']}"],
            cwd="/", cleanup=["rm", "-rf", folder], cleanup_required=True)
        if answers.get("ports"):  # a port slot no other bench uses, so it can run next to them
            steps += plan_ports(folder, answers["ports"])
    if not existing or answers.get("write_nvmrc"):
        steps.append(_nvmrc(answers.get("node") or profile["node"], folder))
    steps += [_get_app(app, folder) for app in apps if not app.get("on_bench")]

    new_site = ["bench", "new-site", site]
    if answers.get("db_name"):
        new_site += ["--db-name", answers["db_name"]]
    new_site += ["--mariadb-root-password", root_pw, "--admin-password", admin_pw]
    drop = ["bench", "drop-site", site, "--force", "--no-backup", "--db-root-password", root_pw]
    add("new-site", f"new-site {site}", new_site,
        _secret_after(new_site, "--mariadb-root-password", "--admin-password"),
        cleanup=drop, cleanup_secret_args=_secret_after(drop, "--db-root-password"))

    if restore:
        flags = (("--with-public-files", "public"), ("--with-private-files", "private"),
                 ("--encryption-key", "backup_key"))
        argv = on_site + ["restore", restore["sql"], "--db-root-password", root_pw]
        if restore.get("partial"):  # bench refuses `restore` for these; loaded over the new site instead
            if restore.get("public") or restore.get("private"):
                raise PlanError("a partial backup cannot be restored together with file archives")
            argv, flags = on_site + ["partial-restore", restore["sql"]], flags[2:]
        for flag, key in flags:
            if restore.get(key):
                argv += [flag, restore[key]]
        add("restore", "restore backup", argv, _secret_after(argv, "--db-root-password", "--encryption-key"))
        if restore.get("site_key"):
            argv = on_site + ["set-config", "encryption_key", restore["site_key"]]
            add("site-key", "set encryption key", argv, (len(argv) - 1,))
        # Before migrate: nothing from the source may send or sync once the site can run code.
        if restore.get("mute_emails"):
            add("mute-emails", "mute outgoing email", on_site + ["set-config", "mute_emails", "1"])
        if restore.get("pause_scheduler"):
            add("pause-scheduler", "pause scheduler", on_site + ["set-config", "pause_scheduler", "1"])
        if restore.get("sanitize"):
            add("sanitize", "hold back queued email, webhooks and alerts", ["sh", "-c", PIPE_SQL, "sh", SANITIZE_SQL] + on_site + ["mariadb"])
        in_backup = set(restore.get("backup_apps") or [])
        # migrate imports every installed app, so one the bench lacks must be forgotten first
        for name in restore.get("backup_apps") or []:
            if name != "frappe" and name not in {app["name"] for app in apps}:
                add(f"forget-{name}", f"remove {name} from installed apps",
                    on_site + ["remove-from-installed-apps", name])
        add("migrate", "migrate", on_site + ["migrate"])
        for app in apps:
            if app["name"] not in in_backup:
                install(app)
        argv = on_site + ["set-admin-password", admin_pw]
        add("admin-password", "set Administrator password", argv, (len(argv) - 1,))
    else:
        for app in apps:
            install(app)

    if not existing:
        add("use", "bench use", ["bench", "use", site])
        add("developer-mode", "set-config developer_mode", on_site + ["set-config", "developer_mode", "1"])
    add("build", "bench build", ["bench", "build"])
    if not restore:
        add("migrate", "migrate", on_site + ["migrate"])
    return steps


def services(answers, before="new-site"):
    """Background processes the site steps need: the bench's own Redis.

    install-app and migrate queue jobs, which fails unless the bench's Redis is up. Outside
    the wizard `bench start` runs it; here it lives only while the site steps run.
    """
    folder = answers["folder"]
    return [{"argv": ["redis-server", f"config/redis_{name}.conf"], "cwd": folder, "before": before}
            for name in ("queue", "cache")]
