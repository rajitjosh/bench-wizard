"""Copy the newest backup of a server's site to this machine. Run by a wizard step, prod/setup.sh on standard input:
    python fetch.py SSH_ARGV_JSON REMOTE_COMMAND INTO
It asks the server for the backup's paths (setup.sh latest-backup), then streams each file with `sudo cat`, so the
files need not be readable by the SSH user. A file that does not arrive whole is removed."""
import json
import os
import shlex
import subprocess
import sys


def main(argv):
    if len(argv) != 4:
        sys.exit(__doc__)
    ssh, remote, into = json.loads(argv[1]), argv[2], argv[3]
    script = sys.stdin.read()
    found = subprocess.run(ssh + [remote], input=script, capture_output=True, text=True)
    if found.returncode != 0:
        sys.exit(found.stderr.strip() or "could not list the backups")
    paths = [line.split(" ", 1)[1] for line in found.stdout.splitlines() if line.startswith("BACKUP ")]
    if not paths:
        sys.exit("the server listed no backup")
    os.makedirs(into, exist_ok=True)
    for path in paths:
        target = os.path.join(into, os.path.basename(path))
        print(f"Copying {os.path.basename(path)}", flush=True)
        with open(target, "wb") as out:
            result = subprocess.run(ssh + [f"sudo -n cat -- {shlex.quote(path)}"], stdout=out, stderr=subprocess.PIPE)
        if result.returncode != 0:
            os.remove(target)
            sys.exit(f"copying {path} failed: {result.stderr.decode(errors='replace').strip()}")
        print(f"  {os.path.getsize(target) / 1024 ** 2:.1f} MB", flush=True)
    print(f"The backup is in {into}", flush=True)


if __name__ == "__main__":
    main(sys.argv)
