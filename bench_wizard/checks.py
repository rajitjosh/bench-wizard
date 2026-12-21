"""Detect and install what a Frappe bench needs on an Ubuntu machine or a Mac (with Homebrew)."""
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile

BUILD_PACKAGES = ["git", "libffi-dev", "libssl-dev", "build-essential", "libmysqlclient-dev", "curl",
                  "software-properties-common"]
CNF_PATH = "/etc/mysql/mariadb.conf.d/99-frappe.cnf"
CNF = """[mysqld]
character-set-client-handshake = FALSE
character-set-server = utf8mb4
collation-server = utf8mb4_unicode_ci
"""
NVM_INSTALL = "https://raw.githubusercontent.com/nvm-sh/nvm/v0.39.7/install.sh"
APT = ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y"]
# Apps started from Finder get a bare PATH, so Homebrew's directories are added on a Mac.
BREW_PATHS = ["/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin", "/usr/local/sbin"]
BREW_PACKAGES = ["pkg-config"]
# Homebrew no longer packages wkhtmltopdf; this is the upstream build (Intel, runs under Rosetta).
WKHTMLTOPDF_PKG = ("https://github.com/wkhtmltopdf/packaging/releases/download/0.12.6-2/"
                   "wkhtmltox-0.12.6-2.macos-cocoa.pkg")
SHIMS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shims")


def _home(home):
    return home or os.path.expanduser("~")


def is_mac(system=None):
    return (system or sys.platform) == "darwin"


def brew_prefix():
    """Where Homebrew lives: /opt/homebrew on Apple silicon, /usr/local on Intel."""
    for prefix in ("/opt/homebrew", "/usr/local"):
        if os.path.exists(os.path.join(prefix, "bin", "brew")):
            return prefix
    return "/opt/homebrew"


def _version_key(text):
    return tuple(int(n) for n in re.findall(r"\d+", text))


def node_bin(node, home=None):
    """The bin directory of the newest nvm-installed Node with this major version."""
    found = glob.glob(os.path.join(_home(home), ".nvm/versions/node", f"v{node}.*", "bin"))
    found = [d for d in found if os.path.exists(os.path.join(d, "node"))]
    return max(found, key=lambda d: _version_key(d.split("/")[-2])) if found else None


def build_env(node, home=None, base=None, system=None):
    """Environment for bench commands: shims, the profile's Node and ~/.local/bin first on PATH."""
    env = dict(os.environ if base is None else base)
    first = [d for d in (SHIMS_DIR, node_bin(node, home), os.path.join(_home(home), ".local/bin")) if d]
    rest = env.get("PATH", "/usr/bin:/bin").split(":")
    if is_mac(system):
        rest += [d for d in BREW_PATHS if d not in rest]
    env["PATH"] = ":".join(first + rest)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _with_system_dirs(path):
    extra = ["/usr/sbin", "/sbin"] + (BREW_PATHS if is_mac() else [])
    return ":".join([path] + [d for d in extra if d not in path.split(":")])


def run_cmd(argv, env=None, input=None, timeout=60):
    env = dict(env or os.environ)
    env["PATH"] = _with_system_dirs(env.get("PATH", ""))
    try:
        result = subprocess.run(argv, env=env, input=input, stdin=None if input is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                                timeout=timeout)
        return result.returncode, result.stdout
    except subprocess.TimeoutExpired:
        return 124, f"{argv[0]} timed out after {timeout}s"
    except OSError as exc:
        return 127, str(exc)


def _first_version(text):
    match = re.search(r"\d+\.\d+(?:\.\d+)?", text or "")
    return match.group(0) if match else ""


def _row(id, title, note, required, status, found=""):
    return {"id": id, "title": title, "note": note, "required": required, "status": status, "found": found}


def _detect_build_mac(run, env):
    tools = [("Xcode command line tools", ["xcode-select", "-p"]), ("Homebrew", ["brew", "--version"]),
             ("git", ["git", "--version"])] + [(p, [p, "--version"]) for p in BREW_PACKAGES]
    missing = [name for name, argv in tools if run(argv, env)[0] != 0]
    found = ("missing: " + ", ".join(missing)) if missing and len(missing) < len(tools) else ("" if missing else "installed")
    return _row("build", "Homebrew and build tools", ", ".join(name for name, _ in tools), "installed",
                "missing" if missing else "ok", found)


def detect_all(profile, run=run_cmd, home=None, system=None):
    env = build_env(profile["node"], home, system=system)
    rows = []

    if is_mac(system):
        rows.append(_detect_build_mac(run, env))
    else:
        rc, out = run(["dpkg-query", "-W", "-f=${Package} ${Status}\n", *BUILD_PACKAGES], env)
        installed = {line.split()[0] for line in out.splitlines() if line.endswith("install ok installed")}
        missing = [p for p in BUILD_PACKAGES if p not in installed]
        rows.append(_row("build", "Git and build tools", ", ".join(BUILD_PACKAGES), "installed",
                         "missing" if missing else "ok",
                         ("missing: " + ", ".join(missing)) if missing and installed else ("installed" if installed else "")))

    python = f"python{profile['python']}"
    probe = ("import sys, venv, ensurepip, sysconfig, os; "
             "h = os.path.exists(os.path.join(sysconfig.get_paths()['include'], 'Python.h')); "
             "print('%d.%d.%d' % sys.version_info[:3], 'headers' if h else 'no-headers')")
    rc, out = run([python, "-c", probe], env)
    if rc == 0 and out.split()[-1:] == ["headers"]:
        rows.append(_row("python", "Python", "with venv and development headers", profile["python"], "ok",
                         out.split()[0]))
    elif rc == 0:
        # Apps with compiled dependencies (mysqlclient, for one) need Python.h to install.
        rows.append(_row("python", "Python", "with venv and development headers", profile["python"],
                         "needs_fix", f"{out.split()[0]}, development headers missing"))
    else:
        rc, out = run([python, "--version"], env)
        if rc == 0:
            rows.append(_row("python", "Python", "", profile["python"], "needs_fix",
                             f"{_first_version(out)}, venv missing"))
        else:
            rows.append(_row("python", "Python", "", profile["python"], "missing"))

    rc, out = run(["mariadbd", "--version"], env)
    match = re.search(r"(\d+\.\d+\.\d+)-MariaDB", out) if rc == 0 else None
    if not match:
        rows.append(_row("mariadb", "MariaDB", "", "10.6+", "missing"))
    else:
        ok = _version_key(match.group(1)) >= (10, 6)
        rows.append(_row("mariadb", "MariaDB", "", "10.6+", "ok" if ok else "needs_fix", match.group(1)))

    note = f"utf8mb4 / utf8mb4_unicode_ci in {os.path.basename(cnf_path(system))}"
    rc, out = run(["my_print_defaults", "mysqld", "server", "mariadb", "mariadbd"], env)
    if rc != 0:
        rows.append(_row("charset", "MariaDB charset", note, "utf8mb4", "missing"))
    else:
        options = {}
        for line in out.splitlines():
            key, _, value = line.lstrip("-").partition("=")
            options[key.replace("_", "-")] = value.strip()
        charset = options.get("character-set-server", "")
        collation = options.get("collation-server", "")
        ok = charset == "utf8mb4" and collation == "utf8mb4_unicode_ci"
        found = " / ".join(v for v in (charset, collation) if v) or "not set"
        rows.append(_row("charset", "MariaDB charset", note, "utf8mb4", "ok" if ok else "needs_fix", found))

    rc, out = run(["redis-server", "--version"], env)
    match = re.search(r"v=(\S+)", out) if rc == 0 else None
    rows.append(_row("redis", "Redis", "", "any", "ok" if match else "missing", match.group(1) if match else ""))

    bin_dir = node_bin(profile["node"], home)
    note = "Only ~/.nvm/versions/node is checked"
    rows.append(_row("node", "Node via nvm", note, profile["node"], "ok" if bin_dir else "missing",
                     bin_dir.split("/")[-2].lstrip("v") if bin_dir else ""))

    rc, out = run([os.path.join(bin_dir, "yarn"), "--version"], env) if bin_dir else (127, "")
    version = _first_version(out) if rc == 0 else ""
    status = "missing" if not version else ("ok" if version.startswith("1.") else "needs_fix")
    rows.append(_row("yarn", "Yarn", f"For Node {profile['node']}", "1.x", status, version))

    rc, out = run(["wkhtmltopdf", "--version"], env)
    version = _first_version(out) if rc == 0 else ""
    rows.append(_row("wkhtmltopdf", "wkhtmltopdf", "", "any", "ok" if version else "missing", version))

    rc, out = run(["bench", "--version"], env)
    version = _first_version(out) if rc == 0 else ""
    rows.append(_row("bench", "Bench CLI", "", "any", "ok" if version else "missing", version))
    return rows


def cnf_path(system=None):
    if is_mac(system):
        return os.path.join(brew_prefix(), "etc/my.cnf.d/99-frappe.cnf")
    return CNF_PATH


def ubuntu_version():
    try:
        with open("/etc/os-release") as fh:
            match = re.search(r'^VERSION_ID="?([\d.]+)', fh.read(), re.M)
            return match.group(1) if match else ""
    except OSError:
        return ""


def _cmd(argv, sudo=False, input=None):
    return {"argv": argv, "sudo": sudo, "input": input}


def _nvm_commands(node):
    nvm = ('export NVM_DIR="$HOME/.nvm"; '
           f'[ -s "$NVM_DIR/nvm.sh" ] || curl -fsSL {NVM_INSTALL} | bash; '
           f'. "$NVM_DIR/nvm.sh" && nvm install {node}')
    npm = f'. "$HOME/.nvm/nvm.sh" && nvm exec {node} npm install -g yarn@1'
    return {"node": [_cmd(["bash", "-c", nvm])], "yarn": [_cmd(["bash", "-c", npm])]}


def _mac_install_commands(profile, arch=None):
    """Homebrew refuses to run as root, so only the wkhtmltopdf package needs sudo."""
    brew = ["brew", "install"]
    pkg = os.path.join(tempfile.gettempdir(), os.path.basename(WKHTMLTOPDF_PKG))
    wkhtmltopdf = [_cmd(["curl", "-fsSL", "-o", pkg, WKHTMLTOPDF_PKG]),
                   _cmd(["installer", "-pkg", pkg, "-target", "/"], sudo=True)]
    if (arch or os.uname().machine) == "arm64":
        wkhtmltopdf.insert(0, _cmd(["softwareupdate", "--install-rosetta", "--agree-to-license"], sudo=True))
    path = cnf_path("darwin")
    return {
        "build": [_cmd(brew + ["git", *BREW_PACKAGES])],
        "python": [_cmd(brew + [f"python@{profile['python']}"])],
        "mariadb": [_cmd(brew + ["mariadb"]), _cmd(["brew", "services", "start", "mariadb"])],
        "charset": [
            _cmd(["mkdir", "-p", os.path.dirname(path)]),
            _cmd(["tee", path], input=CNF),
            _cmd(["brew", "services", "restart", "mariadb"]),
        ],
        "redis": [_cmd(brew + ["redis"])],
        "wkhtmltopdf": wkhtmltopdf,
        "bench": [_cmd(brew + ["pipx"]), _cmd(["pipx", "install", "frappe-bench"])],
        **_nvm_commands(profile["node"]),
    }


def install_commands(check_id, profile, home=None, ubuntu=None, system=None, arch=None):
    if is_mac(system):
        return _mac_install_commands(profile, arch)[check_id]
    python = f"python{profile['python']}"
    commands = {
        # A fresh or long-idle machine may have no package lists yet; every apt row comes after this one.
        "build": [_cmd(["apt-get", "update"], sudo=True), _cmd(APT + BUILD_PACKAGES, sudo=True)],
        "python": [
            _cmd(["add-apt-repository", "-y", "ppa:deadsnakes/ppa"], sudo=True),
            _cmd(["apt-get", "update"], sudo=True),
            _cmd(APT + [python, f"{python}-dev", f"{python}-venv", "python3-pip"], sudo=True),
        ],
        "mariadb": [_cmd(APT + ["mariadb-server"], sudo=True)],
        "charset": [
            _cmd(["tee", CNF_PATH], sudo=True, input=CNF),
            _cmd(["systemctl", "restart", "mariadb"], sudo=True),
        ],
        "redis": [_cmd(APT + ["redis-server"], sudo=True)],
        "wkhtmltopdf": [_cmd(APT + ["xvfb", "libfontconfig", "wkhtmltopdf"], sudo=True)],
        **_nvm_commands(profile["node"]),
    }
    if _version_key(ubuntu if ubuntu is not None else ubuntu_version()) >= (23, 4):
        commands["bench"] = [_cmd(APT + ["pipx"], sudo=True), _cmd(["pipx", "install", "frappe-bench"])]
    else:
        commands["bench"] = [_cmd(["pip3", "install", "--user", "frappe-bench"])]
    return commands[check_id]


def sudo_call(argv, password, input=None, passwordless=False):
    """The argv and stdin for running a command as root.

    When sudo asks for a password it reads the first line of stdin. When it does not
    (NOPASSWD), it reads nothing, so the password must not be sent or it would reach
    the command itself.
    """
    if passwordless:
        return ["sudo", "-n", *argv], input
    return ["sudo", "-S", "-k", "-p", "", *argv], password + "\n" + (input or "")


def sudo_is_passwordless():
    rc, _ = run_cmd(["sudo", "-n", "true"], timeout=20)
    return rc == 0


def check_sudo(password):
    if sudo_is_passwordless():
        return True
    argv, stdin = sudo_call(["true"], password)
    rc, _ = run_cmd(argv, input=stdin, timeout=20)
    return rc == 0


def install(check_id, profile, sudo_password, home=None):
    """Install or fix one prerequisite. Returns {"ok", "log", "error"}."""
    commands = install_commands(check_id, profile, home)
    env = build_env(profile["node"], home)
    if any(c["argv"][0] == "brew" for c in commands) and not shutil.which("brew", path=env["PATH"]):
        return {"ok": False, "error": "command_failed",
                "log": "Homebrew is not installed. Install it from https://brew.sh, then re-check."}
    if any(c["sudo"] for c in commands) and not check_sudo(sudo_password or ""):
        return {"ok": False, "log": "", "error": "wrong_sudo_password"}
    passwordless = sudo_is_passwordless()
    log = []
    for command in commands:
        argv, stdin = command["argv"], command["input"]
        log.append("$ " + " ".join(argv))
        if command["sudo"]:
            argv, stdin = sudo_call(argv, sudo_password or "", stdin, passwordless)
        rc, out = run_cmd(argv, env, input=stdin, timeout=1800)
        log.append(out.rstrip())
        if rc != 0:
            log.append(f"exit code {rc}")
            return {"ok": False, "log": "\n".join(log), "error": "command_failed"}
    return {"ok": True, "log": "\n".join(log), "error": None}


def add_host(host, sudo_password, hosts="/etc/hosts"):
    """Point a site name at this machine in /etc/hosts, through sudo, so a browser can open it."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host or ""):
        return {"ok": False, "error": "bad_host", "log": f"cannot add {host!r} to {hosts}"}
    if not check_sudo(sudo_password or ""):
        return {"ok": False, "error": "wrong_sudo_password", "log": ""}
    try:
        with open(hosts, "rb") as f:
            text = f.read()
    except OSError:
        text = b""
    if any(f[:1] == [b"127.0.0.1"] and host.encode() in f[1:] for f in (l.split(b"#")[0].split() for l in text.splitlines())):
        return {"ok": True, "error": None, "log": ""}  # already there
    line = ("" if not text or text.endswith(b"\n") else "\n") + f"127.0.0.1\t{host}\n"  # never join the last line
    argv, stdin = sudo_call(["tee", "-a", hosts], sudo_password or "", line, sudo_is_passwordless())
    rc, out = run_cmd(argv, input=stdin, timeout=30)
    if rc != 0:
        return {"ok": False, "error": "command_failed", "log": f"could not write {hosts}"}
    return {"ok": True, "error": None, "log": ""}


def verify_mariadb_root(password):
    env = dict(os.environ, MYSQL_PWD=password or "")
    rc, _ = run_cmd(["mariadb", "-uroot", "-e", "select 1"], env, timeout=20)
    return rc == 0


def root_password_sql(password):
    escaped = password.replace("\\", "\\\\").replace("'", "\\'")
    return (f"ALTER USER 'root'@'localhost' IDENTIFIED VIA mysql_native_password "
            f"USING PASSWORD('{escaped}');\nFLUSH PRIVILEGES;\n")


def set_mariadb_root(sudo_password, password):
    """Give MariaDB's root user a password, through sudo. The SQL goes on stdin, not argv."""
    if not check_sudo(sudo_password or ""):
        return {"ok": False, "error": "wrong_sudo_password", "log": ""}
    # sudo may reset PATH, which would hide a Homebrew MariaDB, so the client goes by full path.
    client = shutil.which("mariadb", path=_with_system_dirs(os.environ.get("PATH", ""))) or "mariadb"
    argv, stdin = sudo_call([client], sudo_password or "", root_password_sql(password), sudo_is_passwordless())
    rc, out = run_cmd(argv, input=stdin, timeout=30)
    if rc != 0:
        return {"ok": False, "error": "command_failed", "log": "MariaDB rejected the statement."}
    return {"ok": verify_mariadb_root(password), "error": None, "log": ""}
