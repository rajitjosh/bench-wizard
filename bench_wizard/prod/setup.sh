#!/usr/bin/env bash
# Bench Wizard: set up and look after a Frappe production server. The wizard sends this script over SSH as
#     sudo -n env DOMAIN=... bash -s -- PHASE
# with any secret prepended as a shell assignment on standard input, so none is on a command line or on disk.
# Each phase can run again: it checks what is done already and skips it.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8

PHASE="${1:-}"
U="${FRAPPE_USER:-frappe}"
HOMEDIR="/home/$U"
BENCH="$HOMEDIR/frappe-bench"
STATE=/root/.bench-wizard
ROOTPW_FILE="$STATE/mariadb-root"
SSH_PORT="${SSH_PORT:-22}"

say() { printf '==> %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run as root (the wizard uses sudo -n)"

node_bin() { ls -d "$HOMEDIR"/.nvm/versions/node/v"${NODE:-}".*/bin 2>/dev/null | sort -V | tail -1; }
user_path() { printf '%s' "$HOMEDIR/.local/bin:$(node_bin):/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"; }
# A command as the bench's user, in the bench folder when it exists, with uv, bench and its Node on PATH.
as_user() {
  local dir="$HOMEDIR"; [ -d "$BENCH" ] && dir="$BENCH"
  sudo -u "$U" -H env PATH="$(user_path)" bash -c "cd '$dir' && $1" </dev/null
}
apt_install() { apt-get install -yq -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "$@" </dev/null; }
# The script itself arrives on standard input (bash -s): what runs in it reads /dev/null instead, so no command can
# swallow the rest of the script, and none waits for an answer.

phase_preflight() {
  . /etc/os-release
  case "$ID:$VERSION_ID" in
    ubuntu:22.04|ubuntu:24.04|debian:12) say "$PRETTY_NAME is supported" ;;
    *) die "$PRETTY_NAME is not supported: use Ubuntu 22.04 or 24.04, or Debian 12" ;;
  esac
  local mem free
  mem=$(awk '/MemTotal/ {print int($2 / 1024)}' /proc/meminfo)
  [ "$mem" -ge 1800 ] || die "the server has ${mem} MB of memory; Frappe needs at least 2 GB"
  [ "$mem" -ge 3800 ] || warn "${mem} MB of memory: 4 GB or more is better; swap is added to make up"
  free=$(df -Pm / | awk 'NR == 2 {print $4}')
  [ "$free" -ge 15000 ] || die "only ${free} MB free on /; at least 15 GB is needed"
  say "${mem} MB memory, $((free / 1024)) GB free on /, $(nproc) CPUs, $(uname -m)"
  for port in 80 443; do
    if ss -Hltnp "sport = :$port" | grep -v nginx | grep -q .; then
      die "something other than nginx listens on port $port: $(ss -Hltnp "sport = :$port" | head -1)"
    fi
  done
  if [ -n "${DOMAIN:-}" ]; then
    local resolved public
    resolved=$(getent ahostsv4 "$DOMAIN" | awk '{print $1; exit}' || true)
    public=$(curl -fsS4 --max-time 10 https://checkip.amazonaws.com 2>/dev/null | tr -d '[:space:]' || true)
    if [ -z "$resolved" ]; then
      warn "$DOMAIN does not resolve yet: point its DNS A record at ${public:-this server} before the TLS step"
    elif [ -n "$public" ] && [ "$resolved" != "$public" ]; then
      warn "$DOMAIN points at $resolved, not at this server ($public): fix its DNS A record before the TLS step"
    else
      say "$DOMAIN points at this server ($resolved)"
    fi
  fi
  say "Preflight passed"
}

phase_system() {
  say "Updating the system packages"
  apt-get update -q </dev/null
  apt-get upgrade -yq -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold </dev/null
  apt_install git curl ca-certificates build-essential pkg-config python3-dev python3-venv libffi-dev libssl-dev \
    libmariadb-dev redis-server nginx supervisor fail2ban ufw unattended-upgrades cron openssl \
    fontconfig libxrender1 libxext6 xfonts-75dpi xfonts-base libjpeg-dev zlib1g-dev
  systemctl enable --now redis-server nginx supervisor cron >/dev/null
  say "Security updates install themselves (unattended-upgrades)"
  printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' \
    > /etc/apt/apt.conf.d/20auto-upgrades

  if ! swapon --show --noheadings | grep -q .; then
    local mem size
    mem=$(awk '/MemTotal/ {print int($2 / 1024)}' /proc/meminfo)
    size=$(( mem < 2048 ? 2048 : (mem < 4096 ? mem : 4096) ))
    say "Adding ${size} MB of swap"
    fallocate -l "${size}M" /swapfile || dd if=/dev/zero of=/swapfile bs=1M count="$size" status=none
    chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
    grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
    printf 'vm.swappiness = 10\n' > /etc/sysctl.d/99-bench-wizard.conf && sysctl -q -p /etc/sysctl.d/99-bench-wizard.conf
  fi

  if ! wkhtmltopdf --version 2>/dev/null | grep -q 'patched qt'; then
    . /etc/os-release
    local codename=jammy arch deb
    [ "$ID" = debian ] && codename=bookworm
    arch=$(dpkg --print-architecture)
    deb="/tmp/wkhtmltox_${codename}_${arch}.deb"
    say "Installing wkhtmltopdf with patched Qt, for PDFs"
    if curl -fsSL -o "$deb" "https://github.com/wkhtmltopdf/packaging/releases/download/0.12.6.1-3/wkhtmltox_0.12.6.1-3.${codename}_${arch}.deb" \
        && apt_install "$deb"; then
      rm -f "$deb"
    else
      warn "wkhtmltopdf could not be installed; PDFs will not print until it is"
    fi
  fi
}

phase_firewall() {
  say "Firewall: SSH on port $SSH_PORT, HTTP and HTTPS only"
  ufw allow "$SSH_PORT/tcp" >/dev/null
  ufw allow 80/tcp >/dev/null
  ufw allow 443/tcp >/dev/null
  ufw --force enable >/dev/null
  printf '[sshd]\nenabled = true\nport = %s\nmaxretry = 5\nbantime = 1h\n' "$SSH_PORT" > /etc/fail2ban/jail.d/bench-wizard.conf
  systemctl enable fail2ban >/dev/null && systemctl restart fail2ban
  say "fail2ban bans an address for an hour after 5 failed SSH logins"
}

phase_user() {
  if id "$U" >/dev/null 2>&1; then say "The user $U exists"; else useradd -m -s /bin/bash "$U"; say "Created the user $U"; fi
  chmod 755 "$HOMEDIR"  # nginx serves the bench's assets from here
}

phase_mariadb() {
  apt_install mariadb-server mariadb-client
  local pool
  pool=$(awk '/MemTotal/ {print int($2 / 1024 / 4)}' /proc/meminfo)
  cat > /etc/mysql/mariadb.conf.d/99-frappe.cnf <<EOF
[mysqld]
character-set-client-handshake = FALSE
character-set-server = utf8mb4
collation-server = utf8mb4_unicode_ci
innodb_buffer_pool_size = ${pool}M
bind-address = 127.0.0.1

[mysql]
default-character-set = utf8mb4
EOF
  systemctl enable mariadb >/dev/null && systemctl restart mariadb
  mkdir -p "$STATE" && chmod 700 "$STATE"
  if [ ! -s "$ROOTPW_FILE" ]; then
    local pw
    pw=$(openssl rand -hex 24)
    mariadb -uroot -e "ALTER USER 'root'@'localhost' IDENTIFIED VIA unix_socket OR mysql_native_password USING PASSWORD('$pw');
      DELETE FROM mysql.global_priv WHERE User = ''; DROP DATABASE IF EXISTS test; FLUSH PRIVILEGES;"
    (umask 077 && printf '%s' "$pw" > "$ROOTPW_FILE")
    say "Set a MariaDB root password, kept in $ROOTPW_FILE (root only)"
  fi
  MYSQL_PWD="$(cat "$ROOTPW_FILE")" mariadb -uroot -h127.0.0.1 -e 'SELECT 1' >/dev/null \
    || die "MariaDB does not accept the root password in $ROOTPW_FILE"
  say "MariaDB is ready: utf8mb4, local connections only"
}

phase_tools() {
  [ -n "${PY:-}" ] && [ -n "${NODE:-}" ] || die "PY and NODE are needed"
  say "uv, Python $PY and bench for $U"
  as_user '[ -x ~/.local/bin/uv ] || curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh'
  as_user "uv python install $PY && uv tool install --upgrade frappe-bench"
  say "Node $NODE and yarn for $U"
  as_user '[ -s ~/.nvm/nvm.sh ] || curl -fsSL https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh | PROFILE=/dev/null bash'
  as_user ". ~/.nvm/nvm.sh && nvm install $NODE >/dev/null && nvm alias default $NODE >/dev/null"
  as_user 'command -v yarn >/dev/null || npm install -g yarn --silent'
  as_user 'bench --version && node --version && yarn --version'
}

phase_bench() {
  [ -n "${BRANCH:-}" ] || die "BRANCH is needed"
  if [ ! -d "$BENCH/apps/frappe" ]; then
    if [ -d "$BENCH" ]; then
      ls "$BENCH"/sites/*/site_config.json >/dev/null 2>&1 && die "$BENCH has sites but no apps/frappe; look at it by hand"
      say "Removing the half-made $BENCH of an earlier try"
      rm -rf "$BENCH"
    fi
    say "bench init on $BRANCH"
    as_user "bench init --frappe-branch $BRANCH --python \"\$(uv python find $PY)\" --skip-assets $BENCH"
  fi
  local entry name repo branch
  IFS=';' read -ra entries <<< "${APPS:-}"
  for entry in "${entries[@]}"; do
    [ -n "$entry" ] || continue
    IFS='|' read -r name repo branch <<< "$entry"
    if [ -d "$BENCH/apps/$name" ]; then say "$name is in the bench"; continue; fi
    say "Getting $name ($branch)"
    as_user "bench get-app --skip-assets --branch $branch $repo"
  done
  as_user "echo '$NODE' > .nvmrc && bench build"
}

# The root and Administrator passwords reach `bench new-site` through the bench's common config, for that call only:
# Frappe reads root_password and admin_password from there when they are not on its command line.
secrets_conf() {  # set | clear
  ROOT_PASSWORD="${2:-}" ADMIN_PASSWORD="${ADMIN_PASSWORD:-}" python3 - "$BENCH/sites/common_site_config.json" "$1" <<'EOF'
import json, os, sys
path, what = sys.argv[1], sys.argv[2]
with open(path) as fh:
    conf = json.load(fh)
conf.pop("root_password", None)
conf.pop("admin_password", None)
if what == "set":
    conf["root_password"] = os.environ["ROOT_PASSWORD"]
    conf["admin_password"] = os.environ["ADMIN_PASSWORD"]
with open(path, "w") as fh:  # the same file, so its owner and mode stay
    json.dump(conf, fh, indent=1)
EOF
}

phase_site() {
  [ -n "${DOMAIN:-}" ] || die "DOMAIN is needed"
  local installs="" entry name
  IFS=';' read -ra entries <<< "${APPS:-}"
  for entry in "${entries[@]}"; do [ -n "$entry" ] && installs="$installs --install-app ${entry%%|*}"; done
  if [ ! -d "$BENCH/sites/$DOMAIN" ]; then
    [ -n "${ADMIN_PASSWORD:-}" ] || die "the Administrator password did not arrive"
    trap 'secrets_conf clear' EXIT
    secrets_conf set "$(cat "$ROOTPW_FILE")"
    say "Creating the site $DOMAIN"
    as_user "bench new-site $DOMAIN $installs"
    secrets_conf clear
    trap - EXIT
  else
    as_user "bench --site $DOMAIN list-apps >/dev/null" || die "sites/$DOMAIN is there but does not work: an earlier try \
stopped while making it. Look at it on the server; to start it again, as $U in $BENCH run: bench drop-site $DOMAIN --force \
--no-backup --db-root-password \"\$(sudo cat $ROOTPW_FILE)\", then Set up from The site"
    say "$DOMAIN exists; installing any app it lacks"
    for entry in "${entries[@]}"; do
      name="${entry%%|*}"
      [ -n "$name" ] || continue
      as_user "bench --site $DOMAIN list-apps | grep -qw $name || bench --site $DOMAIN install-app $name"
    done
  fi
  as_user "bench use $DOMAIN && bench --site $DOMAIN set-config host_name https://$DOMAIN && bench --site $DOMAIN enable-scheduler"
}

phase_production() {
  say "nginx and supervisor for the bench"
  as_user "bench config dns_multitenant on"
  (cd "$BENCH" && env PATH="$(user_path)" "$HOMEDIR/.local/bin/bench" setup production "$U" --yes)
  # what bench restart needs: supervisorctl without a password
  (cd "$BENCH" && env PATH="$(user_path)" "$HOMEDIR/.local/bin/bench" setup sudoers "$U")
  nginx -t 2>&1 | tail -1
  systemctl reload nginx
  supervisorctl status || true
}

phase_tls() {
  [ -n "${DOMAIN:-}" ] && [ -n "${EMAIL:-}" ] || die "DOMAIN and EMAIL are needed"
  apt_install certbot python3-certbot-nginx
  local live="/etc/letsencrypt/live/$DOMAIN"
  if [ ! -s "$live/fullchain.pem" ]; then
    say "Asking Let's Encrypt for a certificate for $DOMAIN"
    certbot certonly --nginx --non-interactive --agree-tos -m "$EMAIL" -d "$DOMAIN" \
      || die "Let's Encrypt refused: check that $DOMAIN points at this server and ports 80 and 443 are open (on AWS, in the instance's security group too)"
  fi
  as_user "bench set-ssl-certificate $DOMAIN $live/fullchain.pem && bench set-ssl-key $DOMAIN $live/privkey.pem"
  as_user "bench setup nginx --yes"
  mkdir -p /etc/letsencrypt/renewal-hooks/deploy
  printf '#!/bin/sh\nsystemctl reload nginx\n' > /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh
  chmod 755 /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh
  nginx -t 2>&1 | tail -1 && systemctl reload nginx
  say "HTTPS is on; the certificate renews itself (certbot's timer) and nginx reloads after"
}

phase_backups() {
  as_user "bench setup backups"
  say "Every site is backed up every 6 hours, to sites/<site>/private/backups"
}

phase_health() {
  local failed=0
  for unit in nginx mariadb redis-server supervisor; do
    if systemctl is-active --quiet "$unit"; then say "$unit is running"; else warn "$unit is not running"; failed=1; fi
  done
  supervisorctl status | sed 's/^/    /' || true
  if supervisorctl status | grep -vq RUNNING; then warn "some bench processes are not running"; failed=1; fi
  if [ -n "${DOMAIN:-}" ]; then
    local code
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "https://$DOMAIN/api/method/ping" || true)
    [ "$code" = 200 ] || code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 -H "Host: $DOMAIN" http://127.0.0.1/api/method/ping || true)
    if [ "$code" = 200 ]; then say "$DOMAIN answers"; else warn "$DOMAIN answered HTTP $code"; failed=1; fi
  fi
  df -h / | awk 'NR == 2 {print "==> Disk: " $4 " free of " $2}'
  free -m | awk '/Mem:/ {print "==> Memory: " $7 " MB available of " $2}'
  [ -s "$ROOTPW_FILE" ] && say "The MariaDB root password is in $ROOTPW_FILE on this server"
  return "$failed"
}

# ------------------------------------------------------------ looking after it
phase_status() { phase_health || true; as_user "bench version" 2>/dev/null | sed 's/^/    /' || true; }
phase_restart() { supervisorctl restart all; systemctl reload nginx; phase_health; }
phase_update() {
  say "bench update: backs up each site, pulls, sets up requirements, migrates and builds"
  as_user "bench update --reset"
  supervisorctl restart all
  phase_health
}
phase_backup() { as_user "bench --site all backup --with-files"; }
phase_latest_backup() {
  # paths of the newest database backup of DOMAIN and the files taken with it, one per line, for the wizard to copy
  local dir="$BENCH/sites/$DOMAIN/private/backups" db stem
  db=$(ls -t "$dir"/*-database.sql.gz 2>/dev/null | head -1)
  [ -n "$db" ] || die "no backup of $DOMAIN yet"
  stem="${db%-database.sql.gz}"
  printf 'BACKUP %s\n' "$db" "$stem"-files.tar "$stem"-private-files.tar "$stem"-site_config_backup.json | while read -r tag f; do
    [ -f "$f" ] && printf '%s %s\n' "$tag" "$f"
  done
  return 0
}
phase_logs() {
  for f in "$BENCH"/logs/web.error.log "$BENCH"/logs/worker.error.log "$BENCH"/logs/scheduler.error.log /var/log/nginx/error.log; do
    [ -f "$f" ] || continue
    printf '\n==> %s\n' "$f"
    tail -n "${LINES:-60}" "$f"
  done
}
phase_renew() { certbot renew --no-random-sleep-on-renew; systemctl reload nginx; }

case "$PHASE" in
  preflight|system|firewall|user|mariadb|tools|bench|site|production|tls|backups|health|status|restart|update|backup|logs|renew)
    "phase_$PHASE" ;;
  latest-backup) phase_latest_backup ;;
  *) die "unknown phase: ${PHASE:-none}" ;;
esac
