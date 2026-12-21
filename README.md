# Bench Wizard

A local web wizard that sets up a Frappe bench (version 13, 14, 15 or 16) on Ubuntu or macOS. It checks
prerequisites, installs what is missing, then runs `bench init`, `get-app`, `new-site`
and `install-app` for the apps you choose, optionally restoring a database backup. It can also
**add apps to a bench you already have**, add a new site to it from a backup, or **migrate several of its sites
at once**.

Its **Projects** screen lists every bench on the machine with its sites, ports, memory use and state. From there
you start and stop benches, run `migrate` or `build`, and give each bench ports of its own so several can run side
by side. **Manage** opens one bench up close: open a site signed in as Administrator, back sites up and restore them
as copies, update apps or move them to another branch, read its logs, and download backups from Frappe Cloud. Apps
can come from the catalog, any Git URL, or the free apps in the **Frappe Cloud Marketplace**.

Python 3.10+ standard library only. No build step, no dependencies.

![Project step: pick the Frappe version and a preset](screenshots/1-project.png)

## Contents

- [What you can use it for](#what-you-can-use-it-for)
- [Quick start](#quick-start)
- [How it works](#how-it-works)
- [Using the wizard, step by step](#using-the-wizard-step-by-step)
- [Adding apps to an existing bench](#adding-apps-to-an-existing-bench) · [Migrating several sites at once](#migrating-several-sites-at-once)
- [Projects: every bench on this machine](#projects-every-bench-on-this-machine)
- [One bench up close: sites, apps, backups and logs](#one-bench-up-close-sites-apps-backups-and-logs)
- [Several runs at once](#several-runs-at-once)
- [Production servers over SSH (AWS and others)](#production-servers-over-ssh-aws-and-others)
- [Browser extension: copy apps from a Frappe Cloud site](#browser-extension-copy-apps-from-a-frappe-cloud-site)
- [Which GitHub account it uses](#which-github-account-it-uses)
- [Catalog: your own apps and presets](#catalog-your-own-apps-and-presets)
- [Appearance: colours, dark mode and backgrounds](#appearance-colours-dark-mode-and-backgrounds)
- [macOS](#macos) · [Troubleshooting](#troubleshooting) · [Tests](#tests) · [Notes](#notes) · [Future plans](#future-plans) · [License](#license)

## What you can use it for

| You want to… | What the wizard does for you |
|---|---|
| **Onboard a developer** on a fresh Ubuntu or Mac | Installs Python, Node (via nvm), MariaDB, Redis, wkhtmltopdf, Yarn and the Bench CLI, then builds a working bench and site in one run. |
| **Reproduce a production issue locally** | Restores a `.sql`/`.sql.gz` backup (plus public/private files) as a new site, with switches that mute email, pause the scheduler and hold back webhooks/SMS so the copy cannot reach real customers. |
| **Mirror a Frappe Cloud site** | The [browser extension](#browser-extension-copy-apps-from-a-frappe-cloud-site) copies the site's apps, repos and branches into the wizard, so your local bench matches what runs in the cloud; [Frappe Cloud backups](#backups-from-frappe-cloud) brings its data down too. |
| **Try an app** on a bench you already use | [Existing-bench mode](#adding-apps-to-an-existing-bench) fetches only what is missing, installs it on the site you pick and rebuilds assets. |
| **Standardise team setups** | A shared `catalog.json` (or your own `~/.config/bench-wizard/catalog.json`) gives everyone the same versions, apps and presets. |
| **Run several projects on one machine** | [Projects](#projects-every-bench-on-this-machine) finds every bench, shows which share ports, and gives each its own web, Socket.IO and Redis ports so they can run at the same time. |
| **Start, stop and watch benches** | Start or stop any bench from one screen, see the memory each running bench holds, and get a warning when memory or disk runs low. |
| **Migrate many sites after a pull** | [Migrate sites](#migrating-several-sites-at-once) backs up and migrates the sites you tick, side by side, each with its own log, and says which patch failed and why. |
| **Look into a site quickly** | [Open as Administrator](#sites) opens the desk already signed in; the bench's [logs](#logs) are searchable, with errors in red. |
| **Copy a site for testing** | **Clone** on a site's row streams it into a new site, in the same bench or another: a UAT copy with email muted and the scheduler paused. Or [back it up](#backups) and **Restore as a new site**. |
| **Keep apps up to date** | [Check for updates](#apps) shows how many commits each app is behind; **Update** or **Change branch** pulls, migrates and builds. Uncommitted work is stashed, never lost. |
| **Upgrade to the next Frappe version** | [Upgrade](#upgrade) picks each app's branch for it from what the app says it supports, then upgrades the bench in place (new Python environment included) or starts a new bench with those apps. |
| **Try a Marketplace app** | Pick a free app from the [Frappe Cloud Marketplace](#3-apps); the wizard finds its repository and the branch for your Frappe version. |
| **Put a site in production** | [Servers](#production-servers-over-ssh-aws-and-others) sets up a server you already have (AWS, DigitalOcean, your own) over SSH: firewall, MariaDB, bench, site, nginx, HTTPS and backups; then status, update, restart, logs and backup downloads from one screen. |
| **Work with private apps** | Paste a token-carrying HTTPS URL or choose an SSH host alias; the token is kept in memory only and scrubbed from logs. |

## Quick start

On a fresh machine, first get Git and a Python of 3.10 or later; the wizard installs everything else:

- **Ubuntu 22.04 or later** already has Python: `sudo apt install git` (or use GitHub's **Download ZIP**).
- **Mac:** install [Homebrew](https://brew.sh) (it brings Git), then `brew install python`, since the Mac's own
  `python3` is 3.9.

```bash
git clone https://github.com/rajitjosh/bench-wizard.git
cd bench-wizard
./start.sh                                # or: python3 -m bench_wizard
```

It opens `http://127.0.0.1:<port>/` in your browser (local only, token protected). Keep the terminal open
while you use it; press Ctrl+C, or **Quit Bench Wizard** in the side bar, to stop. Benches you started from the
wizard keep running.

| Option | What it does |
|---|---|
| `--install-desktop` | Adds an app-menu icon and exits (on a Mac: `~/Applications/Bench Wizard.app`). |
| `--app` | Opens the wizard in a window of its own and stops when that window is closed. The desktop icon uses this. |
| `--no-browser` | Starts the server and prints the URL without opening a browser. |
| `--port N` | Listens on port `N`. By default it takes the first free port of 47615–47619 (the extension looks there). |

**The desktop icon.** A window of its own needs Chrome, Chromium, Edge or Brave; set
`BENCH_WIZARD_BROWSER=/path/to/browser` to pick one. Without any of them the wizard opens in a tab of your default
browser (Firefox, Safari) and keeps running after the tab is closed, until you press **Quit Bench Wizard**. Opening
the icon again goes back to that wizard. The icon points at this folder: after moving or renaming it, run
`./start.sh --install-desktop` again. To remove the icon, delete `~/.local/share/applications/bench-wizard.desktop`
(Linux) or `~/Applications/Bench Wizard.app` (Mac). Whatever the wizard prints when started from the icon goes to
`~/.local/state/bench-wizard/app.log`.

## How it works

The wizard is a small Python HTTP server bound to `127.0.0.1` that serves a single-page UI. Every request
from the page carries a per-run token, so other local pages cannot drive it. Nothing is written to disk until
you press **Start setup** on the Review step; the [Projects](#projects-every-bench-on-this-machine) screen only reads
files until you press one of its buttons.

```mermaid
flowchart LR
    A[Project<br/>version, preset,<br/>folder, site] --> B[System check<br/>install what's missing]
    B --> C[Apps<br/>catalog, list or<br/>custom repos]
    C --> D[Review<br/>exact commands +<br/>pre-flight checks]
    D --> E[Run<br/>live log, retry,<br/>cancel]
    E --> F[Done<br/>how to start<br/>and update]
    A -. existing bench .-> C
```

Behind the Run step, a new bench is built in this order. Apps are installed in dependency order, worked out
from each app's own `pyproject.toml` and `hooks.py`, and from what each app customizes in the others
([how](#how-the-install-order-is-worked-out)):

```mermaid
flowchart TD
    init["bench init (Frappe branch, Python, Node)"] --> get["bench get-app (each app, dependencies first)"]
    get --> site{Site data}
    site -->|New empty site| new["bench new-site"]
    site -->|Restore from backup| restore["bench new-site + restore"]
    new --> install["install-app (each app)"]
    restore --> safety["Safety switches: mute email,<br/>pause scheduler, hold back side effects"]
    safety --> migrate["remove unselected apps from the site,<br/>migrate, install-app for apps not in the backup,<br/>set Administrator password"]
    install --> finish["bench use, developer mode on,<br/>bench build"]
    migrate --> finish
    finish --> done((Bench ready))
```

## Using the wizard, step by step

### 1. Project

Choose **Create a new bench** or **Add apps to an existing bench** ([see below](#adding-apps-to-an-existing-bench)).
For a new bench pick:

- **Frappe version.** Version 15 (Python 3.11, Node 18) or Version 16 (Python 3.14, Node 24).
- **Preset.** A starting set of apps, for example *Plain ERPNext* or *Empty Frappe*. Folder and site name follow
  the preset until you edit them.
- **Bench folder** (must not exist yet, no spaces), **site name** (`*.localhost` opens in Chrome and Firefox
  without a hosts entry), optional **database name**, and the **Administrator password**.
- **Site data.** A new empty site, or **Restore from backup**: a `.sql`/`.sql.gz` path, optional public/private
  file archives, an optional backup encryption key and the source site's `encryption_key`.

Until you press **Start**, **Start over** in the side bar clears every choice and goes back to this step. It asks
first, and nothing on disk changes.

### 2. System check

![System check: every prerequisite with required and found versions](screenshots/2-system-check.png)

Each prerequisite is listed with the version required and found. Only failing rows are installed: with `apt`
and sudo on Ubuntu, or Homebrew on a Mac. The wizard then needs the **MariaDB root password** to create the
site database. Click **Verify**. If root has no password yet (a fresh install), it can set the one you typed.
**Continue** unlocks once every row is OK and the password is verified.

### 3. Apps

![Apps: catalog apps with branches and requirements, plus a custom app card](screenshots/3-apps.png)

- Tick apps from the catalog; each shows its repo, branch (tags work too) and what it requires. Selecting an
  app also selects what it needs.
- **Add a custom app** from any Git URL. Its name and requirements are read from the repository: only
  `pyproject.toml` and `hooks.py`, so adding is quick even for a big app. Its other files are read once, at
  Review, to [work out the install order](#how-the-install-order-is-worked-out).
- **Paste an app list** as JSON, `[{"url": "…", "branch": "…"}]`. This is what the
  [extension](#browser-extension-copy-apps-from-a-frappe-cloud-site) fills for you.
- **Frappe Cloud Marketplace.** Type an app's name (the list is the Marketplace's published apps) and click
  **Look up**. The wizard reads the app's public Marketplace page for its repository, supported versions and
  whether it is free, then lists the repository's branches with the one for your Frappe version first. **Add app**
  adds it like a custom app. A repository the page links to that is private or gone is reported as such.
- **Import from Frappe Cloud** shows whether the extension is connected.

![Frappe Cloud Marketplace: look up an app, see its versions and price, pick a branch](screenshots/8-marketplace.png)

Private HTTPS URLs may carry a token (`https://<token>@github.com/org/repo.git`). It is passed to git through
the environment, held in memory for the session only, and scrubbed from logs.

### 4. Review

![Review: summary, install order and pre-flight checks](screenshots/4-review.png)

The exact commands that will run (secrets shown as `••••`), the install order, and pre-flight checks: bench
folder free, MariaDB login, disk space, `git ls-remote` for every app, Python, Bench CLI and Node.
**Start setup** is disabled while any check fails.

#### How the install order is worked out

An app is installed after every app it **declares**: `[tool.bench.frappe-dependencies]` in its `pyproject.toml`,
`required_apps` in its `hooks.py`, and its `requires` in the catalog. A missing declared app is added for you
("added because … needs it").

Custom apps often build on another app without declaring it, and then fail to install before it: their fixtures add
Custom Fields to a DocType that does not exist yet, or their hooks override a class that cannot be imported. So the
wizard also reads what each app **customizes**, from the clone it already makes (no app code runs):

| Where | What is read | Points to |
|---|---|---|
| `hooks.py` | the DocTypes in `override_doctype_class`, `extend_doctype_class`, `doc_events`, `doctype_js`, `doctype_list_js`, `doctype_tree_js`, `permission_query_conditions`, `has_permission`, `override_doctype_dashboards`, `standard_queries` | the app that has that DocType |
| `hooks.py` | every dotted path, e.g. `"erpnext.selling.x"` in `override_whitelisted_methods` | that app |
| `fixtures/*.json` | the DocType each record customizes (`dt`, `doc_type`, `document_type`, `ref_doctype`, `reference_doctype`): Custom Fields, Property Setters, Client Scripts, Workflows, Print Formats… | the app that has that DocType |
| `*.py` | `import` and `from … import` lines, for apps with up to 400 `.py` files | that app |

A DocType belongs to the picked app that has its `doctype/<name>/` folder. Each such link puts the app after the
other one, and Review says why, e.g. *Platform Commons App after ERPNext: it hooks into Company events*. What apps
declare wins: a link that would contradict it is left out, with a notice. When an app imports, or names in
`hooks.py`, a catalog app that is not picked, Review shows a note with **Add** *app*; nothing is added unless you
click it.

When an app's files cannot be read in time (a big app on a slow connection), the plan goes ahead without them
and Review names the app: its install order then follows only what it declares. **Re-run checks** tries again.

Limits: a DocType is only matched to apps in the list, so an app that customizes ERPNext's DocTypes but never
imports `erpnext` gets no **Add ERPNext** note when ERPNext is not picked. An app already on a site that breaks when
another app is installed under it cannot be fixed by ordering; the run screen [names that app](#5-run) instead.

### 5. Run

A live log for each step. If a step fails, the run stops there. Fix the cause, then **Retry step N**. If the step
cannot run over a partial result, the wizard cleans that up first. **Cancel** stops the current step and leaves
what was created on disk. The run is listed under **Runs** in the side bar, so you can start
[another one](#several-runs-at-once) and come back to it.

### 6. Done

How to start the bench (`cd <folder> && nvm use && bench start`, or **Start** on the Projects screen), the site URL
and login, the installed apps, and the command to update later:

```bash
cd ~/frappe-bench && nvm use && bench update --pull --build --patch
```

For a restored site it also lists which safety switches were applied.

## Adding apps to an existing bench

![Existing bench: load a bench folder, then pick a site or add one from a backup](screenshots/5-existing-bench.png)

Choose **Add apps to an existing bench** on the Project step, type the bench folder (the one holding `apps/`
and `sites/`) and click **Load bench**. The wizard reads:

- the **Frappe version**, from `apps/frappe/frappe/__init__.py`. Any version works, 13 and 14 included; for one
  the catalog does not list, Python comes from the bench's own `env`. (New benches are set up on the catalog's
  versions only, since the wizard has to know which Python and Node to install.)
- the **Node version**, from the bench's `.nvmrc`, or your nvm default if there is none,
- the **apps in the bench**, from `sites/apps.txt`,
- each **site** and the apps installed on it, via `bench --site <site> list-apps`.

Then pick one of:

- **An existing site.** The wizard goes straight to Apps. Apps already in the bench show *already in the bench*
  and are only installed on the site; the rest are fetched.
- **New site from a backup.** Restore a production backup as a new site of this bench, for example to look
  into an issue. You get the same file, key and safety-switch fields as a new bench.
- **Migrate sites.** Run `bench migrate` on several sites of the bench at once; see
  [below](#migrating-several-sites-at-once).

```mermaid
flowchart LR
    load[Load bench] --> pick{Site}
    pick -->|existing site| nvmrc["write .nvmrc<br/>(if missing, or an app needs newer Node)"]
    nvmrc --> get["bench get-app<br/>(only apps not in the bench)"]
    get --> cache["bench --site … clear-cache"]
    cache --> inst["bench --site … install-app"]
    inst --> build["bench build"]
    pick -->|new site from a backup| restore["new-site + restore + migrate<br/>in this bench"]
```

Nothing in this mode removes anything from the bench, and the existing site keeps its own database login, so the
MariaDB root password is not needed unless you add a site. If the bench has no `.nvmrc`, or an app needs a newer
Node than the bench uses, the wizard writes the bench's `.nvmrc` so `nvm use` picks the right one.

### Will the new apps fit?

Before an app is fetched into a bench that has apps already, Review checks it against them, as Pilot does:

- **Versions, both ways.** The new app's `[tool.bench.frappe-dependencies]` and
  `[tool.bench.optional-frappe-dependencies]` ranges are compared with the exact versions on the bench (not only the
  major version), and every app already on the bench has its ranges for the new app compared with the branch picked.
  `crm supports whatsapp >=1.7.0,<2.0.0, but the branch picked is whatsapp 2.0.0` is caught here, before the install.
- **PyPI packages.** The bench's own pip runs `pip install --dry-run` of the new apps' requirements, with every other
  app's requirements as constraints (uv's `uv pip install --dry-run` if that pip is too old). Without the constraints
  pip would quietly replace `PyMySQL 1.1.2`, which Frappe pins, with the version the new app asks for. A clash is
  shown with the app that asked for each package:

  ```
  ERROR: Cannot install PyMySQL==1.1.0 because these package versions have conflicting dependencies.
  Already required by:
    PyMySQL==1.1.2  # frappe
  ```

Both are warnings: Review still lets you start, since a range nobody maintains can be wrong. Requirements with extras
or URLs cannot be constraints and are left out. Offline, the PyPI check says it was skipped.

## Migrating several sites at once

![Three sites of one bench migrating side by side while another bench builds its assets](screenshots/7-migrate-sites.png)

Load a bench on the Project step, choose **Migrate sites** and tick the sites. With **Back up each site first** (on
by default), each site runs `bench --site <site> backup --with-files` and then `migrate`, in the same step, so a
site's migrate waits for its own backup. **Start migrate** runs the sites at the same time, each with its own log. The
run starts the bench's own Redis while it works, since migrate queues jobs. If some fail, **Retry failed** runs only those
again. The Projects screen's **Migrate** button does the same for one site, or all of a bench's sites, without the
wizard steps.

![A failed migrate: the patch it stopped in, what that kind of error usually means, and the error itself](screenshots/14-migrate-diagnosis.png)

When a migrate fails, the run screen says **why**: the patch it was in (the last `Executing … in` line), the kind
of failure, with what it usually means, and the error line itself. It recognises a missing column, a missing table,
duplicate rows, a value too long for its column, and text where a number belongs.

### Develop an app from your own clone

**Develop an app…** on the bench page runs an app from a git clone you keep elsewhere (your editor, your branches,
your commits), as Pilot's dev workspace does, without copying it into the bench:

1. `apps/<app>` becomes a symbolic link to your folder, and the app is added to `sites/apps.txt`.
2. It is installed into the bench's environment with `pip install --editable`, its Node packages are installed if it
   has a `package.json`, and it is built.
3. Each site you pick gets the app installed and developer mode on, so DocTypes you change in the desk are written
   back into your clone.

From then on `bench start` runs whatever is in your folder, committed or not. Review checks that the folder holds a
Frappe app on a branch, that the bench has no app of that name yet, and whether the app's version ranges and
packages fit the bench's other apps. The wizard never writes to your clone; to stop, uninstall the app from its sites
and delete the link. A front end that imports packages from `frappe`'s `node_modules` (`frappe-ui` apps) may not
resolve them through the link; if `bench build` says so, install them in your clone with `yarn`.

### Clone this bench

**Clone bench…** on the bench page makes a second bench with the same apps, as Pilot's `clone-bench` does, to try a
branch, an upgrade or a risky change while this bench stays as it is. bench copies the apps itself with
`bench init NEW --clone-from THIS`:

- **Apps as they are now** (`--clone-without-update`): each app's folder is copied as it is, with its branch and any
  uncommitted work. Nothing is fetched, so it works offline.
- **Each app's latest commit**: the copies are reset to their last commit and pulled from their remotes.

The new bench gets its own Python environment on the same Python version, the next free ports, the same Node in
`.nvmrc`, and a build. No site is copied; use **Clone** on a site's row to copy one into the new bench.

### When a migrate fails: skip the patch, or undo

Pilot treats a migrate as something to recover from, not just retry. The wizard does the same:

- **Back up first** keeps each backup for Undo. Right after `bench --site … backup --with-files`, the wizard notes
  that backup and the commit every app is on, in `sites/<site>/.bench-wizard/before-migrate.json`. If the backup
  cannot be found, the migrate does not start. **Update** and **Change branch** on the bench page, and **Upgrade**, back
  up every site this way before they pull, while **Back up first** is ticked.
- **Room for the backups.** Before backing up, Review adds up each site's last backup (or its files and a guess for
  its database) and refuses when the disk could not hold them with 0.5 GB left over.
- **Skip this patch and migrate again.** When the failure names the patch and the site, the run screen offers to
  record that patch as done in the site's Patch Log, as Frappe 16's `bench bypass-patch` does (the wizard does it with
  `bench execute frappe.modules.patch_handler.update_patch_log` so Frappe 13 to 15 work too), then migrates again.
  Only skip a patch you have checked: what it would have changed stays as it is.
- **Undo last migrate.** A site with a kept backup has this button on the bench page. It restores the site's database
  and files from that backup with `bench --site … restore --force`, and on request moves the apps that have moved
  since back to their commits from then (`git checkout BRANCH` and `git reset --keep COMMIT`, which refuses rather
  than lose uncommitted work; the newer commits stay on the remote), sets up requirements and builds. It needs the
  MariaDB root password. The run screen's **Undo: restore from before…** opens that form.

A bench whose upgrade also gave it a new Python environment still has the old one as `env-before-upgrade`; moving
the apps back does not swap it back.

## Projects: every bench on this machine

![Projects: memory and disk left, every bench with its sites, ports and state, and Start, Migrate and Build buttons](screenshots/6-projects.png)

Click **Projects** in the side bar. The wizard looks for benches (a folder with `apps/frappe` and `sites/`) up to
three folders deep in your home folder, skipping hidden folders and the inside of benches, so the scan takes well
under a second.

![Where benches are found: the folders searched, and Browse… open on a folder with two benches in it](screenshots/15-folder-explorer.png)

**Where benches are found**, at the bottom, lists the folders searched. Type a path or click **Browse…** to walk
the disk in the page: folders that are benches are marked, with an **Add bench** button, and **Search this folder**
adds the folder you are in, so benches up to three folders below it are listed too (for example `/srv/benches`). A
bench folder added on its own is listed by itself. The × on a chip takes it off the list; nothing on disk changes.
Searched folders are kept in `~/.local/state/bench-wizard/folders.json`; benches added by hand, and every bench the
wizard creates, in `benches.json` next to it.

**This machine** shows free memory and disk, how many benches are running and the memory they hold. A red bar and
a note appear when less than 2 GB of memory or 10 GB of disk is free; the same note shows on the Review step before
you start a run.

Each bench row has:

| Control | What it does |
|---|---|
| **Site** | The site Migrate acts on, or *All sites*. |
| **Start** | Runs `bench start` in the bench, in a session of its own, so it keeps running after you close the wizard. Its output goes to the bench's `logs/bench-start.log`. It is refused while one of the bench's ports is in use, and if `bench start` stops within 3 seconds (for example Redis could not bind its port), its last lines are shown. |
| **Stop** | Stops the bench the way Ctrl+C does: honcho stops every process it started. |
| **Migrate** / **Build** | Run `bench --site … migrate` or `bench build` right away, as a run you can follow under **Runs**. |
| **Manage** | Opens the [bench's own page](#one-bench-up-close-sites-apps-backups-and-logs). Clicking the bench's name does the same. |
| **Ports** | The bench's web, Socket.IO, file watcher, Redis cache and Redis queue ports. Ports shared with another bench are outlined in red. |

The **All / Running** chips above the table show every bench or only the ones running now. In a window narrower
than about 1,640 pixels, Start, Stop, Migrate and Build show only their icons (their names show on hover), so the
table fits without scrolling sideways.

![Dark theme with the Running filter: only the benches that are running, with their Stop buttons](screenshots/10-dark-running.png)

### Benches that Pilot manages

A bench made by Frappe's [Pilot](https://github.com/frappe/pilot) has a `bench.toml`. Pilot runs that bench's
processes and owns its config and ports, so the wizard lists it with a **Pilot** badge and opens its page, but never
changes it. Start, Stop, Migrate, Build, port changes and every button on its page that changes something are refused,
with the `pilot -b NAME …` command to use instead. **Auto-allocate ports** keeps a Pilot bench's ports and moves the
other bench.

### Ports of its own for every bench

`bench init` picks ports by looking only at sibling bench folders, so benches in different folders usually all get
8000, 9000, 11000 and 13000, and only one of them can run at a time. The wizard gives each bench a **slot** *n*,
with every port at bench's default plus *n*:

| Slot | Web | Socket.IO | File watcher | Redis cache | Redis queue |
|---|---|---|---|---|---|
| 0 (bench's defaults) | 8000 | 9000 | 6787 | 13000 | 11000 |
| 1 | 8001 | 9001 | 6788 | 13001 | 11001 |
| *n* | 8000 + *n* | 9000 + *n* | 6787 + *n* | 13000 + *n* | 11000 + *n* |

**Auto-allocate ports** fills in new ports for every bench that shares one with another. Running benches keep
theirs; each moved bench gets the first slot no bench uses and nothing on the machine listens on. Check the
highlighted fields (or type your own) and click **Apply port changes**. For each bench this runs three steps:

1. `bench config set-common-config` for the ports and the Redis URLs in `sites/common_site_config.json`,
2. `bench setup redis`, which rewrites `config/redis_cache.conf` and `redis_queue.conf`,
3. sets `--port` on the `web:` line of the bench's `Procfile`, leaving its other lines as they are.

A bench uses its new ports the next time it starts, so its sites then open on the new web port. New benches made
by the wizard get a free slot from the start.

## One bench up close: sites, apps, backups and logs

![A bench's page: its sites with their apps and actions, and its apps after Check for updates](screenshots/11-bench-page.png)

**Manage** on the Projects screen opens one bench: its version, web port and Node, whether it is running (with
**Start** or **Stop** at the bottom), and four sections. Every action that changes something runs like any other run,
with a live log, **Retry** and **Cancel**, and ends with **Back to the bench**.

### Sites

Each site shows the apps installed on it. On each site:

| Button | What it does |
|---|---|
| **Open as Administrator** | Opens the site's desk in a new tab, already signed in, using Frappe's own login. A stopped bench is started first, since the sign-in is kept in its Redis and its web server serves the desk; the tab waits, up to a minute, until both answer. The site's name must open in a browser: names ending in `.localhost` always do; any other needs a line in `/etc/hosts`, which the wizard offers to add for you (`127.0.0.1 <site>`, through sudo, so it asks for your password), then signs you in. |
| **Own port** | Serves the site on a web port of its own as well, so it also opens by IP address from another device. See [below](#a-site-on-a-port-of-its-own). **Remove own port** undoes it. |
| **Back up** | `bench --site … backup --with-files`. **Back up all** does every site, side by side. |
| **Config** | Edits the site's `site_config.json`. Passwords and keys show as `********` and keep their value unless you type a new one; the file must stay valid JSON, and the database login (`db_name`, `db_password` and every other `db_*` key) and `encryption_key` cannot be changed or removed, since the database and the site's encrypted values depend on them. |
| **Health** | What Pilot's devtools show, read with the site's own database login (MariaDB must be running; the bench need not be): queries running on its database now, scheduled jobs that failed in the last 7 days with their tracebacks, and the latest 50 Error Log entries. Read only. |
| **Clone** | Copies the site into a new site, in this bench or another bench on this machine that has every app it uses, as Pilot's `clone-site` does. `mariadb-dump --single-transaction` of the site is streamed straight into a new database with its own login (no dump file on disk), and its public and private files are copied (copy-on-write on APFS, Btrfs and XFS). The copy keeps the source's `encryption_key`, so its stored passwords still read, but not its host name, domains or limits; it starts with outgoing email muted and the scheduler paused, and can also hold back queued email, webhooks and alerts. A copy into another bench is migrated to that bench's code, then gets the Administrator password you give. It needs the MariaDB root password, passed to the copy on standard input; a copy that fails removes its database and folder. MariaDB sites only. |
| **Drop** | `bench drop-site`, after asking for the MariaDB root password. bench backs the site up first and moves its folder to `archived_sites`. |
| **×** on an app | `bench --site … uninstall-app … --yes`, after you confirm. bench backs the site up first; the app stays in the bench. |

**Migrate all**, with **Back up first**, migrates every site of the bench as described [above](#migrating-several-sites-at-once).

#### A site on a port of its own

All sites of a running bench are up at once on its one web port; the address's host name picks the site
(`http://a.localhost:8000`, `http://b.localhost:8000`). An IP address names no site, so to open a site from a phone
or another machine, give it a port of its own: **Own port** adds one line to the bench's `Procfile`,

```
web_b_localhost: bench --site b.localhost serve --port 8100
```

and `bench start` runs it next to the bench's own web server. `bench --site` pins Frappe's dev server to that site
whatever the address, and it listens on every network interface. The port is the first one from 8100 that no bench
or site uses and nothing listens on. The site's row then links to `localhost:8100` and `<this machine's IP>:8100`.
It applies from the bench's next start, so **Stop** and **Start** a running bench.

- Live updates (progress bars, realtime notifications) work only at the site's name: Frappe's Socket.IO tells the
  site from the address, which here is `localhost` or an IP.
- Other devices need the port open in the firewall, e.g. `sudo ufw allow 8100/tcp`.
- Each own port is one more web server process, about 150 to 250 MB.
- A production bench has no `Procfile` (nginx serves it); there, give the site a port in its nginx config.

### Apps

Each app's branch and last commit. **Check for updates** fetches each app's remote branch and shows how many new
commits it has, or *Up to date*; *Local changes* means files in the app were edited. **Update** pulls the new
commits (`bench update --pull --apps <app>`). Both then run `bench setup requirements`, migrate every site and build
that app's assets.

**Change branch** lists the repository's branches and the app's own, including ones never pushed (*local only*), and
moves the app to the one you pick with `git checkout`. It works for any app with a Git repository: one added with
`get-app`, or your own from `bench new-app` with an `origin` remote. A branch the app does not have yet is fetched on
its own, and a shallow clone stays shallow.

- Uncommitted changes are never thrown away. The button becomes **Stash and switch**, which stashes them first;
  `git stash pop` in the app's folder brings them back. (`bench switch-to-branch` runs `git checkout -f`, which
  discards them, so the wizard does not use it.)
- Untick *Migrate the sites after a switch* to move the code only, for quick hops between feature branches.
- A migrate is not undone by switching back. Before moving to another major version, back the sites up.

### Upgrade

Moves the whole bench to another Frappe version. Pick the version and press **Check**; for each app the wizard shows
the branch it would move to and why:

- Frappe, ERPNext and the other catalog apps take their branch for that version.
- Any other app (Helpdesk, CRM, your own) gets the first of `version-N`, `main`, `master`, `develop` and its current
  branch whose `pyproject.toml` says it supports the new Frappe (`[tool.bench.frappe-dependencies]`). A branch that
  declares nothing is picked by its name, and the row says to check it. An app no branch supports blocks the upgrade.
- Apps the new branches require, and the Node they need, are worked out the same way as for a new bench.
- An app with no remote stays on its branch.

It also says whether the bench's own Python can run the new version (Frappe 16 needs Python 3.14). Stop the bench
first: the wizard will not upgrade a running one. If the new version's Node is missing, the page offers to install it
with its Yarn. Then choose:

- **Upgrade this bench**, as Frappe Cloud does: back up every site, move the apps (uncommitted changes are stashed if
  you tick the box), give the bench a new Python environment when it needs one (the old one is kept as
  `env-before-upgrade`; to go back, `rm -rf env && mv env-before-upgrade env` and switch the apps back), write
  `.nvmrc`, add new apps, then `bench setup requirements`, migrate every site and `bench build`.
  An app that already has a local branch of that name (from an earlier switch) moves to it as it is; press **Update**
  afterwards to pull its newer commits.
- **Make a new bench instead**, which leaves this one as it is. The wizard starts a new setup for that version with
  the picked apps and branches ready under *Paste an app list*; back the sites up here and restore a backup into it.

#### What your apps must change

After a check, **Make the report** compares your own apps' code with the new version. Apps from Frappe itself start
unticked, because they make their own branch for it. The new version's code of Frappe, ERPNext and the apps yours
requires is cloned once into `~/.cache/bench-wizard/trees/` and reused. The scanner
([`bench_wizard/upgrade_scan.py`](bench_wizard/upgrade_scan.py), standard library only) then reports, worst first:

- core functions and imports the app uses that were removed, moved or changed;
- overrides whose original method changed, and override classes that do not inherit the class they replace (an error
  on Frappe 16);
- fields of standard DocTypes the app relies on that were removed, became mandatory or changed type;
- the known breaking changes for Version 15 → 16: query-builder syntax in `get_all`, `db.commit()` in doc events,
  `set_value` on Single DocTypes, `/app` links, version pins and more. Other version pairs get the first three only.

The scanner points at places to look; some findings are false alarms. With
[Claude Code](https://claude.com/claude-code) installed and signed in, tick **Also have Claude review the findings**:
Claude reads the app and both versions' code, drops false alarms and writes what to change, with an effort estimate.
It runs as `claude -p --restricted --allowed-tools Read Grep Glob Skill`, so it can read files but not run commands
or change anything, and it loads the skill in [`bench_wizard/claude-plugin`](bench_wizard/claude-plugin) for that run
only; nothing is installed into your Claude settings. It sends the app's code to Anthropic through your Claude login,
counts against your usage, and takes a few minutes per app.

Reports are listed on the bench page and saved under `~/.local/state/bench-wizard/upgrade-reports/`.

### Backups

![Backups: the bench's own, ready to restore as a new site, and a Frappe Cloud site's backups](screenshots/12-backups.png)

Every backup in the bench's sites, newest first, with the files it has and its size. **Restore as a new site** opens
the wizard's [New site from a backup](#adding-apps-to-an-existing-bench) form for this bench, filled in. That is how
to **copy a site**, for example for UAT: back it up, then restore it under a new name. The copy starts with outgoing
email muted and the scheduler paused.

#### Backups from Frappe Cloud

Type a Frappe Cloud site's address (`mysite.frappe.cloud`) and click **Ask for access**. The wizard shows a code
and a link; someone on that site's team signs in to Frappe Cloud, opens the link and approves the request, checking
the code matches. **Check again** then lists the site's backups; **Download into this bench** fetches one into
`fc-backups/<site>/` in the bench, where it shows under Backups, ready to restore. **Take a new backup** asks
Frappe Cloud for a fresh one, and **Remove** withdraws the access.

- Nothing is configured in the wizard: no API key or Frappe Cloud login. The approval is the permission.
- It uses Frappe Cloud's migration API, which serves a site's offsite backups. Sites from several teams can be
  listed at once, each with its own access.
- **Frappe Cloud address** is `https://cloud.frappe.io` for everyone, except an organisation that runs its own
  Frappe Cloud (Press); each site keeps the address it was added with.
- The access token is kept in `~/.local/state/bench-wizard/frappe-cloud.json`, readable only by you. The download
  links are signed and short-lived, and are not written to the run's log.

### Logs

![Logs: a bench's log with an error and its traceback in red](screenshots/13-logs.png)

Pick any file in the bench's `logs/` folder. **Search** keeps only the lines with the text, **Errors only** keeps
error lines and tracebacks (shown in red anyway), and **Follow** adds new lines as the bench writes them.

## Several runs at once

Every setup, migrate, build or port change is a **run**, listed under **Runs** in the side bar with its state.
While one runs you can click **New setup** and start another: a second bench, a migrate in another bench, a build.

A setup you have not started yet waits for you. Go to Projects, a bench or a run halfway through, and the side bar
shows **Continue setup** with the step and the site, e.g. *Review · erp.localhost*; the steps above it lead back to
any step already done. The answers are also kept in the browser, so a reload or a closed tab loses nothing but the
passwords and backup encryption keys, which are never stored: the wizard opens on Project to ask for them again,
then goes on from there. A reload on Projects, a bench or a run reopens that page.
Click a run to see its steps and log again; the × removes a finished run from the list. Two runs that work in the
same bench folder are refused, so they cannot get in each other's way. Closing the window does not stop runs:
reopen the wizard's URL to come back to them.

## Production servers over SSH (AWS and others)

**Servers** in the side rail sets up a production server you already have, from this machine, over SSH, and then
looks after it. The wizard creates no cloud server and holds no cloud credentials: start an instance on AWS (or
anywhere), give the wizard its address, and it does the rest.

**What the server needs first**

- A fresh **Ubuntu 22.04 or 24.04, or Debian 12**, with 2 GB of memory or more (4 GB is better) and 20 GB of disk.
- An SSH login from this machine for a user that can `sudo` without a password. On AWS that is `ubuntu` (or `admin`
  on Debian) with the instance's key pair; give the `.pem` file as the key, or leave the key empty to use your SSH
  agent and `~/.ssh/config`. The server's host key is accepted the first time and checked every time after.
- The site's domain, with a DNS A record pointing at the server, and ports 22, 80 and 443 open. On AWS the
  instance's **security group** must allow 80 and 443 as well; the server's own firewall is set up by the wizard.
- Public apps from the catalog. A private app needs the server to have its own access to the repo; add it there
  later with `bench get-app`.

**Set up** runs twelve steps, each a step of its own on the run screen, about 20 to 40 minutes in all:

| Step | What it does |
|---|---|
| Check the server | OS, memory, disk, that ports 80 and 443 are free, and whether the domain points at the server. |
| System | Updates the system, installs the build and runtime packages, Redis, nginx, supervisor and wkhtmltopdf with patched Qt, adds swap on a server without it, and turns on automatic security updates. |
| Firewall | `ufw` lets in only SSH (on the port the wizard connects to), HTTP and HTTPS; `fail2ban` bans an address for an hour after 5 failed SSH logins. |
| The frappe user | The user the bench runs as. |
| MariaDB | utf8mb4, local connections only, memory sized to the server, anonymous users and the test database removed. A random root password is made **on the server** and kept in `/root/.bench-wizard/mariadb-root`, readable by root only. |
| Tools | uv with the catalog's Python for the version, bench, nvm with its Node, and yarn, for the frappe user. |
| Bench and apps | `bench init` on the version's branch, `bench get-app` for each app, `bench build`. |
| The site | `bench new-site` with the apps, as the default site, with its `host_name` and the scheduler on. |
| nginx and supervisor | `bench setup production`, with `dns_multitenant` on and sudoers for `bench restart`. |
| HTTPS | A Let's Encrypt certificate (`certbot --nginx`), set on the site with `bench set-ssl-certificate` and `set-ssl-key`; certbot renews it and nginx reloads after. |
| Scheduled backups | `bench setup backups`: every site every 6 hours. |
| Check it answers | nginx, MariaDB, Redis and supervisor running, every bench process up, and `/api/method/ping` answering. |

Every step checks what is done already and skips it, so a failed step can be retried from the run screen, and
**Set up** can start again from any step (**Start from**).

**Nothing secret leaves this machine on a command line or stays on it.** Each step is
`ssh … sudo -n env DOMAIN=… bash -s -- STEP`, with the script ([`bench_wizard/prod/setup.sh`](bench_wizard/prod/setup.sh))
sent on standard input; nothing is uploaded. The Administrator password you type goes ahead of the script on that
same input, only to the site step, and reaches `bench new-site` through the bench's config for that one call. The
list of servers (`servers.json` in the wizard's state folder) holds only addresses, users, key paths and what each
server runs.

**Looking after it**, from each server's card:

| Action | What it does |
|---|---|
| **Check connection** | Logs in and reports the OS, memory, free disk, and whether passwordless sudo works. |
| **Status** | Services, every bench process, whether the site answers, disk and memory, and app versions. |
| **Error logs** | The latest lines of the web, worker and scheduler error logs and nginx's. |
| **Back up now** | `bench --site all backup --with-files`. |
| **Download a backup** | Backs up now, then copies that backup (database, files, private files, site config) to `~/bench-wizard-backups/<domain>`, ready to restore as a site of a bench here. |
| **Restart** | Restarts the bench's processes and reloads nginx, then checks it answers. |
| **Update** | `bench update --reset` (each site backed up first, apps pulled, migrate, build), then restart and check. |
| **Renew HTTPS** | `certbot renew` now, rather than waiting for its timer. |

**Remove from list** forgets a server here; the server itself is left as it is.

## Browser extension: copy apps from a Frappe Cloud site

`extension/` is a small browser extension for Chromium-based browsers (Chrome, Edge, Brave). It lists
the apps on one of your Frappe Cloud sites as `[{"app", "url", "branch", "commit"}]` and sends them to the
wizard's Apps step.

### Install it

Browsers do not let a web page install an extension, so you load it once by hand. The wizard's Apps step shows
these steps in its **Import from Frappe Cloud** card until the extension connects, and its **Show folder** button
opens the `extension` folder for you.

| Browser | Open this page | Then |
|---|---|---|
| Chrome | `chrome://extensions` | Turn on **Developer mode** (top right) → **Load unpacked** → pick `bench-wizard/extension`. |
| Edge | `edge://extensions` | Turn on **Developer mode** (left sidebar) → **Load unpacked** → pick `bench-wizard/extension`. |
| Brave | `brave://extensions` | Turn on **Developer mode** (top right) → **Load unpacked** → pick `bench-wizard/extension`. |

Then pin it: click the puzzle-piece icon in the toolbar and pin **Bench Wizard: Frappe Cloud export**.

Firefox and Safari are not supported (the extension uses a Chromium Manifest V3 service worker).

**Updating.** After `git pull`, open the extensions page and click the reload icon on the extension's card.
**Removing.** Click **Remove** on the same card.

### Use it

1. Start the wizard and go to the **Apps** step. The Import from Frappe Cloud card turns to *connected* within a
   minute of the browser starting (or right after you load the extension).
2. Log in at `cloud.frappe.io/dashboard` (or `frappecloud.com/dashboard`). Open a site there to preselect it,
   then click the extension's icon.
3. Pick the site if needed and click **Send to Bench Wizard**. The list lands in **Paste an app list** for you to
   check before you click to add it. **Copy JSON** and **Download** work too, for example to share the list.

```mermaid
sequenceDiagram
    participant You
    participant Ext as Extension (popup)
    participant FC as Frappe Cloud dashboard tab
    participant W as Bench Wizard (127.0.0.1:47615–47619)
    Ext->>W: hello (on install, browser start, every minute)
    W-->>Ext: {"app": "bench-wizard"} → card shows "connected"
    You->>Ext: click icon
    Ext->>FC: press.api.site.all / installed_apps (your login)
    FC-->>Ext: apps, repos, branches, commits
    You->>Ext: Send to Bench Wizard
    Ext->>W: send app list
    W-->>You: list appears in "Paste an app list" (nothing is cloned yet)
```

### Privacy and limits

- It calls the dashboard's own API (`press.api.site.all`, `press.api.site.installed_apps`) from inside the
  dashboard tab with your existing login. It stores nothing and needs no API key.
- These are internal dashboard endpoints, so a Frappe Cloud change may break it.
- Private repos still need your own Git token, or an [SSH host alias](#which-github-account-it-uses), in the wizard.
- A site may run an older commit than its branch head; the wizard clones the branch.
- The wizard listens on the first free port of 47615–47619 so the extension can find it. With `--port` it cannot.
- The two calls the extension makes need no token but are refused unless they come from an extension
  (`Origin: chrome-extension://…`), which web pages cannot fake. They only fill the import box.

## Which GitHub account it uses

With several GitHub accounts as SSH host aliases in `~/.ssh/config`, pick the one the wizard uses in
`~/.config/bench-wizard/settings.json`:

```json
{"github_ssh_host": "github-work"}
```

Every GitHub URL the wizard fetches (HTTPS or SSH, for `bench init`, `get-app` and the checks) then goes over
SSH through that alias and its key. It is passed to git through the environment of the wizard's own commands
only; your git config and other projects are unchanged. A token inside a URL still wins for its owner. The
bench's own remotes keep their original URLs, so a later `bench update` uses your normal git setup.

## Catalog: your own apps and presets

`catalog.json` lists Frappe versions, apps and presets. Add your own in `~/.config/bench-wizard/catalog.json`;
it is merged on top, and its presets show a *Local* badge.

```json
{
  "apps": {
    "my_app": {
      "title": "My App",
      "description": "Our internal customisations.",
      "repo": "git@github.com:my-org/my_app.git",
      "branches": {"version-15": "version-15", "version-16": "develop"},
      "requires": ["frappe", "erpnext"],
      "private": true
    }
  },
  "presets": {
    "my-stack": {"title": "My stack", "description": "ERPNext and My App.", "apps": ["erpnext", "my_app"]}
  }
}
```

An app with no branch for the chosen Frappe version shows *Not available* and cannot be selected.

**Save as preset**, at the bottom of the Apps step, writes this file for you: it keeps the apps you picked as a
preset with the name you give it. Apps the catalog has are only named and keep the catalog's branch; any other app
(a custom repository, a Marketplace app) is added to your catalog with its branch for the Frappe version you are on,
and keeps the branches it was saved with for other versions. A token in an app's URL is never written. Saving under a
name that exists replaces that preset. Your presets are listed under **Preset** on the Project step, each with a
button to remove it; the apps it named stay in your catalog.

## Appearance: colours, dark mode and backgrounds

![The Appearance panel: colour, light or dark mode, and a background](screenshots/9-appearance.png)

The palette button next to the title opens **Appearance**:

- **Colour.** Ocean (the default), Teal, Forest, Violet, Rose, Amber or Slate. The interface follows Material
  Design 3: each colour is a seed from which the whole set of tones, for buttons, selected cards, notes and the
  side bar, is worked out.
- **Mode.** Light, Dark, or System, which follows your computer's setting as it changes.
- **Background.** None, a drawn scene (Mountains, Waves, Dots) tinted in the chosen colour, or **Photo**: your own
  image. The photo is scaled down to at most 2400 pixels on its long side and kept as a JPEG of a few hundred KB;
  **Dim** sets how strongly it is faded behind the screens (never below 45%), and the page heading gets a panel of
  its own so it stays readable on any picture. **Change image** and **Remove** sit under it.

The choice is kept in the browser (its local storage), not in a file, so another browser starts with the defaults.

## macOS

Install [Homebrew](https://brew.sh) first; the wizard installs everything else through it, as your user.
Homebrew no longer packages wkhtmltopdf, so the wizard installs the upstream `.pkg` with sudo; it is an Intel
build and runs under Rosetta on Apple silicon. MariaDB runs as a Homebrew service, and the charset settings go to
`$(brew --prefix)/etc/my.cnf.d/99-frappe.cnf`. The app icon is `bench_wizard/web/icon.icns`, built from
`icon-mac.svg` (render it at 1024px, make an `.iconset` with `sips`, then run `iconutil -c icns`). In `--app` mode the wizard keeps running until you quit the
browser window with ⌘Q, since closing a window does not quit a Mac app.

The Projects screen finds running benches with `ps` and `lsof`, since macOS has no `/proc`. Its scan of your home
folder skips `Library`, `Pictures`, `Movies` and `Music`; looking in `Desktop`, `Documents` or `Downloads` may make
macOS ask once whether Terminal (or Python) may read that folder. Allow it if your benches live there. Opened in
Safari rather than in its own window, the wizard needs Safari 16.2 or later for its colours; on Safari before 17 the
Appearance panel opens without the browser's popover support.

The window belongs to a browser process of its own, so in the Dock it shows as a second browser icon (and
a minimised window goes into that icon when "Minimise windows into application icon" is on). Opening Bench
Wizard again, from Spotlight or the Applications folder, brings that window back, un-minimising it; only
if it was closed does a new one open. The wizard drives its window over the browser's DevTools protocol
on a private pipe (`--remote-debugging-pipe`), not a network port.

On Linux the launcher's `StartupWMClass` lets the desktop focus the open window itself. A snap browser
(Ubuntu's Chromium) keeps its window profile in `~/snap/<name>/common/`, since snaps cannot use hidden
folders in your home, and runs without the DevTools pipe, so reopening there opens a new window.

## Troubleshooting

| Symptom | What to do |
|---|---|
| The desktop icon does nothing | Read `~/.local/state/bench-wizard/app.log`. "needs Python 3.10 or later" on a Mac means Finder found the system `python3`; run `brew install python`. |
| **Continue to apps** stays disabled | Every System check row must be OK *and* the MariaDB root password verified. |
| "MariaDB did not accept this password" | Correct it, or on a fresh install use **Set this as the root password** (needs sudo). |
| **Start setup** is disabled | A pre-flight check failed. Fix it (for example remove a leftover bench folder) and click **Re-run checks**. |
| A step failed during Run | Open the step's log, fix the cause, then **Retry step N**. `pip`/`yarn` cache clashes usually pass on retry. |
| The extension card never shows *connected* | Start the wizard without `--port`, reload the extension, and make sure ports 47615–47619 are not all taken. |
| "new benches are set up on Version 15, Version 16 only" | A bench of another version can be used as an existing bench, but the wizard sets up new benches only on the catalog's versions. |
| **Open as Administrator** says the bench "may need longer" | The bench was started but its Redis did not take the sign-in within a minute. Wait a moment and click it again; the bench's `logs/bench-start.log` shows what it is doing. |
| "… does not resolve on this machine" | The site's name does not open in a browser. Let **Open as Administrator** add `127.0.0.1 <site>` to `/etc/hosts` when it asks, or add the line yourself in a terminal (`echo "127.0.0.1 <site>" \| sudo tee -a /etc/hosts`), or use a site name ending in `.localhost`. |
| A Frappe Cloud site stays *Pending* | The request has not been approved yet. Someone on the site's team must open the approval link while signed in to Frappe Cloud. |
| A migrate failed with *Missing column* or *Duplicate rows* | The note under the run names the patch. Fix the data or run the patch it depends on, then **Retry failed**. |
| A site shows "Cannot read its apps" | `bench --site <site> list-apps` failed. Check that MariaDB is running and the site's config is valid. |
| **Start** says "port N is in use" | Another bench (or program) holds that port. Stop it, or use **Auto-allocate ports** and **Apply** so this bench gets ports of its own. |
| **Start** says "bench start stopped right away" | The lines shown come from `logs/bench-start.log` in the bench. A Redis "Address already in use" means a port clash; a missing `Procfile` means the bench needs `bench setup procfile`. |
| "another run is still working in this bench folder" | Wait for that run (under **Runs**) to finish, or cancel it. |
| A Marketplace app's branches cannot be listed | Its Marketplace page links to a repository that is private or gone. Ask the publisher for access, or add the app from where it lives now as a custom app. |
| **Stop**, or the running state, is unavailable | Running benches are found through `/proc` on Linux and `ps` plus `lsof` on a Mac. If neither works, stop a bench with Ctrl+C where it runs. |
| The Marketplace says "cannot reach Frappe Cloud" | Check the network. On a Mac with Python from python.org, the wizard already retries certificate errors with `curl`; running *Install Certificates.command* in that Python's folder fixes Python itself. |

## Tests

```bash
python3 -m unittest discover -s tests
```

## Notes

- Bench folder paths must not contain spaces.
- Passwords and tokens are never shown in logs, and never written to disk, except the Frappe Cloud access token
  (in a file only you can read) when you ask for access to a site.
- A new bench always goes into a new folder. Existing-bench mode only adds apps, or a new site, to a bench. Removing
  something (Drop, uninstalling an app) happens only on a bench's own page, after you confirm it, and bench backs the
  site up first.
- Screenshots in this README were taken from the wizard itself, with demo benches, a placeholder home folder and a
  stand-in `bench` command.

## Future plans

- **One System check install at a time.** Homebrew and apt hold locks, so installs started from two runs at once
  should queue rather than fail.
- **A Docker sandbox bench.** A throwaway bench in a container for trying something out, or for a functional team
  to test on without setting up a machine.
- **Appearance that follows you.** Keep the colour, mode and background with the wizard's settings instead of in
  one browser.

Concurrent `pip` and `yarn` runs share caches and can occasionally fail; retrying the step is the fallback.

## License

[MIT](LICENSE)
