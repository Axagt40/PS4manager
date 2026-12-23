# PS4 Manager

A small desktop app for a **jailbroken PS4 over GoldHEN's FTP server**. It manages **plugins**
(no FileZilla, no renaming `plugins.ini` to `.txt`, no manual editing), browses the console's
**files**, **installs, removes and moves packages** (`PKG manager`) — from a direct link or
from a `.pkg` sitting on your PC — and **installs Minecraft: Java Edition mods** into the Roberix launcher by dropping any mod file.
It is built to grow further PS4 tools, so the name stays general.

The PKG manager's back end lives in `pkg_manager.py` next to the app, and the Minecraft tool's in
`mc_mods.py` (standard library only, no `pip install` there either).

```
python3 ps4_manager.py      # start the app
```

Everything the app writes (`ps4_manager_config.json`, `backups/`, `title_cache.json` and the
local `plugins.ini` copy) stays next to the script and is ignored by git, and so are the two test
suites, which are kept locally and are not published. The `PS4-Manager.sh` shortcut in the parent
folder is only a local launcher for the same command and is not part of this repository.

It remembers your PS4's address, connects on startup and shows every plugin from
`/data/GoldHEN/plugins.ini` grouped into **Default (every game)** and one group per title id
(e.g. `CUSA12345 — Your Game`, names are read from your console). A click on the
**State** column enables/disables a plugin, and the change is written back to the console.

---

## Screenshots

*The screenshots use sample plugin, mod and package names and a sample console address. Your PS4's
IP and library will differ.*

### Plugin tool

![PS4 Manager plugin tool](screenshots/ps4-manager-plugins.png)

*GoldHEN plugins grouped by default and per-game sections, with enabled/disabled state and the full
path on the PS4.*

### Minecraft Java mods

![PS4 Manager Minecraft Java mods](screenshots/ps4-manager-minecraft.png)

*A Fabric instance with enabled and disabled mods, plus the drop area for jars, archives and mod
packs.*

### PKG manager

![PS4 Manager PKG manager](screenshots/ps4-manager-pkg.png)

*Console installer status, installing from a link or this PC, and packages already on the PS4.*

### Settings

![PS4 Manager settings](screenshots/ps4-manager-settings.png)

*Saved PS4 connection details and the paths the app manages over FTP.*

---

## PS4 jailbreak settings

PS4 Manager connects to a **jailbroken PS4 running GoldHEN**. Before connecting, run GoldHEN and
enable its servers:

1. **GoldHEN → Server Settings → Enable FTP Server** — port `2121`, anonymous login with no
   password (the app's defaults).
2. **Enable PayLoader Server** (BinLoader) — port `9090`. This is optional and only needed for
   payload features: the connected notification, **Homebrew dev → Send payload…**, or letting the
   PKG manager push an installer payload. The app also probes ports `9020` and `9021`.
3. Optional: **KLog Server** — port `3232`, used by **Homebrew dev → Read kernel log**.

For installing and uninstalling packages, also start **Remote Package Installer** (port `12800`),
or put an installer payload such as `rpi.bin` in `payloads/` so the PKG manager can start the
service over BinLoader. Sending and deleting `.pkg` files over FTP needs only the FTP server.

![GoldHEN Server Settings with FTP and PayLoader enabled](screenshots/goldhen-server-settings.jpg)

*GoldHEN → Server Settings: **Enable FTP Server** and **Enable PayLoader Server** are both ticked.*

The full checklist, paths, `config.ini` values and troubleshooting are in
**[JAILBREAK.md](JAILBREAK.md)**.

---

## Features

**Plugin tool**
- Every plugin listed with its real state (`● Enabled` / `○ Disabled`) and full path on the PS4.
- Click the *State* cell (or the name, or press `space`) to toggle → writes `=true` / `=false`.
- Entries that are missing from `/data/GoldHEN/plugins/` are flagged with `⚠` so you notice
  broken entries before GoldHEN starts complaining.
- **Add plugin** dialog with the two scope checkboxes: *Default — every game* or
  *Game specific — one title*. For a game you either pick from your installed games or type a
  new title id; the plugin file can be picked from the console's plugins folder, uploaded from
  your PC, or typed by hand. (Verified against a real console: the display name comes from each
  game's `param.sfo`.)
- Enable all / disable all, remove entries, right-click menu (enable, disable, remove, download
  from the console, copy path), `F5`/`Ctrl-R` to reload, `Ctrl-S` to save.
- Comments, blank lines, section order and any exotic lines in `plugins.ini` are preserved —
  a toggle changes only the value it has to change.

**Plugin files**
- Browse, upload, download, delete, create folders — all over FTP.

**Minecraft Java mods** (its own entry in the sidebar, beside the plugin tool)
- The console plays *Minecraft: Java Edition* through the **Roberix launcher** (Minu Studio),
  which keeps every instance in `/data/orbis-jdk/launcher/instances/<id>/game/`. That `game/`
  folder is what a PC launcher calls `.minecraft`, so its `mods/` folder is where Fabric, Quilt,
  Forge and NeoForge look for jars — and its `shaderpacks/` folder is where Iris (or OptiFine)
  looks for shaders.
- **Drop anything**: a `.jar`, `.zip`, `.mrpack`, `.rar`, `.7z`, `.tar.gz`, or a folder (a mod
  folder, a `mods/` folder, an unpacked pack). The page reads the file instead of trusting its
  name: a jar is a mod, the file with a `shaders/` folder inside it is a shader pack, an archive
  is unpacked and every jar inside is used, and a `.mrpack` has the mods its index lists
  downloaded and hash-checked (a Modrinth pack does not contain the jars themselves).
- **The instance decides what fits.** Its Minecraft version and loader are read from the
  instance (its metadata, else its `libraries/`), and each jar says for itself which loader and
  Minecraft range it was built for (`fabric.mod.json`, `quilt.mod.json`,
  `META-INF/mods.toml`/`neoforge.mods.toml`, `mcmod.info`). A mod built for another loader or
  another Minecraft version is reported before it is copied, so a crash is not the first you
  hear of it. Shader packs go to `shaderpacks/` and need Iris (Fabric/Quilt) or OptiFine/Forge.
- Installed mods are listed in **Enabled / Disabled** groups with name, version, loader and
  size. **Double-click** (or *Enable / Disable*) renames the jar to `.jar.disabled`, which is
  how every launcher turns a mod off; **Remove** deletes it from the console, **Download** copies
  it back to this PC, **Show in file browser** jumps to the folder. A search box and
  **All / Enabled / Disabled** chips narrow the list, with `showing x of y` in the footer.
- **Pick the instance** from the combobox when the launcher has several; the choice is saved.
  **Change instances folder …** points the page somewhere else if the launcher's data ever moves.
- Dropping the same file again replaces the copy already there, and every upload is size-checked
  by the FTP layer, so a broken transfer is reported instead of leaving a jar the loader rejects.
- **Drag & drop** straight onto the page, with the same optional `tkinterdnd2` install as before;
  without it, **Add mods …** (multi-select) and `Ctrl+V` of a file copied in your file manager do
  exactly the same. Nothing exists on the console until the launcher has made an instance, and
  the page says so instead of inventing a folder.
- Restart the instance in the launcher after adding something — the loader reads `mods/` at
  launch, and Iris only shows shader packs it can see at that point.

**PKG manager** (its own entry in the sidebar, beside the plugin tool)
- **Install from a link**: paste a `http(s)://` URL to a `.pkg` (or to a `.json` manifest) and the
  PS4 downloads and installs it by itself. Some Remote Package Installer builds only take a plain
  `http://` link and answer an `https://` one with *Unexpected element value of parameter
  'packages'*; there the file is downloaded on the PC first (a progress line in the log says so) and
  then streamed to the console the way *Install from this PC* does, so the link works anyway.
- **Install from this PC**: pick a `.pkg` on your PC and it is streamed to the console over HTTP
  while it installs. Nothing has to be copied to the console first, and no menu on the PS4 is
  touched. The console does the fetching, so the PC's LAN port (`9898` by default) has to be
  reachable from the PS4 — with `ufw` active that means `ufw allow from <PS4 ip> to any port 9898`,
  and a blocked port shows up as the install service dropping the request, not as a PC error. Split packages (`name_0.pkg`, `name_1.pkg`, …) are sent as one package, in order.
- Live progress for every phase the console reports — *preparing*, *downloading* (with MB
  counters) and *installing* — plus a **Stop** button, and the task id is logged. Some Remote
  Package Installer builds report the copy counter as 100 from the first second, which would make a
  finished download look finished before it is: there the page shows *finishing* and asks the
  console's title list whether the title id really exists yet (read from the package's name or the
  content id inside its header) before it says *Installed.*
- **Readable install errors**: when the console refuses an install or a task fails, the code it
  sends is explained in words — *the PS4 has no free space for this package (0x80990039)*,
  *this title is already installed, or an install for it is already queued (0x80990015)* — instead
  of a bare number. Thirty codes a package install can hit are covered, including the HTTP
  statuses a link install ends with; an unknown code still says it came from the console's
  installer and shows the hex value.
- **Send a .pkg …** / **Delete from PS4**: move package files onto the console over FTP and remove
  them again (default folder `/data/pkg`, changeable in `ps4_manager_config.json` as `pkg_dir`).
- **Send a folder …**: point it at a folder (your Downloads, a USB stick) and every `.pkg` in it is
  copied onto the console in one go — several packages at once, files the console already has
  skipped. What lands there is what GoldHEN's package installer reads, so the packages can then be
  installed on the PS4 itself, with no PC and no FileZilla in the middle.
- **Automatic verification**: nothing counts as sent until it is checked — an upload that a
  connection reset interrupted is started over from the first byte, then every package is read
  **back** off the console and its MD5 is compared with the file on your PC (streamed, nothing is
  written to disk). Sizes are compared first, so a truncated copy is caught without reading it.
  Each result is a line in the log (*Show log*) with byte counts, and a mismatch turns the send
  status red instead of passing for a finished transfer. The read-back costs about one more send
  per package, which is the price of actually knowing the copy is intact.
- **Automatic repair**: a package that does not verify is fixed without asking — the damaged copy
  is removed from the console, sent again and re-checked, twice at most. Only when that still fails
  is the copy taken away and the send reported as failed, so `/data/pkg` never keeps a `.pkg` the
  console's installer would choke on half-way through. A send over FTP that dies completely removes
  its own partial file for the same reason.
- **Installed on the PS4** lists the console's titles (system apps hidden, names from your title
  cache) and can **uninstall** one without touching the console.
- Installing and uninstalling need one small homebrew service on the console — *Remote Package
  Installer*, listening on port 12800. The page checks for it automatically, starts it for you when
  it can (next bullet) and otherwise explains the one-time setup (*How to set it up*). Sending and
  deleting files only needs GoldHEN's FTP, so that half works with no extra setup at all.
- **Automatic installer start**: drop an installer payload into `payloads/` — `rpi.bin`, `rpi.elf`,
  `installer.bin` or `installer.elf`, i.e. one of the payloads the PC tools in the scene push
  through GoldHEN's BinLoader — and the PKG manager sends it by itself the first time it finds port
  12800 dead, waits for the service to answer and then carries on with the install, no extra click
  and no trip to the setup notes. The app bundles **no** third-party payload, so that file has to be
  one you put there yourself; with no such file nothing is sent and the page keeps pointing at the
  one-time setup. It is sent once per session at most, because BinLoader takes a single connection.

**Safe by default**
- Automatic local backup of `plugins.ini` before every upload (including a `-before` copy),
  browsable and restorable from the *Backups* dialog.
- Settings has *Save changes automatically*: toggles can go straight to the console, with a
  debounce so a flurry of clicks becomes one upload.

**Saved PS4 (auto-connect)**
- Settings has a **Saved PS4** card: fill in address/port/user/password once and press
  **Save settings** — they are written to `ps4_manager_config.json` and every later start connects
  on its own, with nothing to type.
- The card always states what the next start will do, e.g.
  *“✔ Next start: connects automatically to 192.168.1.50:2121 as anonymous.”* or a warning when
  *Connect automatically on startup* is switched off.
- Addresses you used before appear as one-click **Saved PS4s** buttons; **Forget saved PS4** deletes the
  stored address, password and history in one go.
- The details are kept even if you just type them and close the window, and the header **Connect**
  button saves whatever is in the form before dialling.
- The password (only needed for non-anonymous logins) is stored as plain text in the config file and
  the card says so.

**Payload server (optional)**
- Settings has a **Payload server** card for GoldHEN's payload server (*BinLoader*, default port
  `9090`). Fill in the address and it connects **together with FTP, on the same Connect button** —
  no second button and no second step. GoldHEN can bind `9090`, `9020` or `9021`: all three are
  tried, and the header/log name the port that answered, so a stale port number is not a dead end. A second pill in the header says *Payload off*,
  *Payload ready* or *Payload no reply*, and a payload server that stays silent never costs you the
  FTP session: you still get connected, the status line just says "FTP only" and why.
- Leave the address empty and the manager never opens the port. *Use the PS4 address above* copies
  the console's IP, *Test payload server* reports what answered and probes what is typed right now,
  even before saving.
- **“PS4 Manager connected” on the console** — *off by default; switch it on in the Payload server
  card.* The app ships **one small payload of its own** (`payloads/notify.elf`, source and makefile
  in `payloads/notify/`) and, with the switch on, pushes it through BinLoader once after a
  successful connect: it shows the notification, writes nothing to the console and returns. A PS4
  has no notification API you can reach over the network, so a payload is the only way to draw
  one — and that is also its catch. It uses BinLoader's single connection, and on some GoldHEN
  builds a notification sent by a payload **never renders on screen**: there the loader's own
  “Payload received” line is what you see, and the app's log says exactly what happened (verified
  on such a build with this payload *and* with the payload SDK's own reference sample). To use your
  own words, rebuild it — see `payloads/README.md`.
- The same route is what starts the PKG manager's console-side installer: an installer payload in
  `payloads/` (see the PKG manager section) is pushed through BinLoader by itself when port 12800 is
  dead. `Payloader` (in `ps4_manager.py`) can also push **any** payload file you supply — that is the
  hook for your own payloads, and the app never bundles somebody else's binary.
- *Payload no reply* means nothing accepted a connection on the payload ports - the console-side
  server is the missing half, not the app. In GoldHEN's menu open **Settings -> Servers** and switch
  **BinLoader** on (it shows its port, `9090` unless you changed it); recent builds offer *ELF and
  BIN, over TCP and HTTP POST*. Merely visiting that page is not enough, the setting has to be
  enabled - and GoldHEN's BinLoader is marked *experimental*: on some builds it stops listening
  after a single connection, so toggle it again if it worked once and then stopped.

**Homebrew dev** (its own sidebar entry)
- **Build a .pkg here**: point it at an OpenOrbis PS4 toolchain (plus an LLVM `clang`/`ld.lld` and,
  on minimal Linux installs, a folder holding `libssl.so.1.1` / `libtinfo.so.5`) and at a project
  folder with a `Makefile`. *Build .pkg* runs `make` with `OO_PS4_TOOLCHAIN`, `PATH`,
  `LD_LIBRARY_PATH` and `DOTNET_SYSTEM_GLOBALIZATION_INVARIANT` set, streams the output into the
  page and reports the `.pkg` that appeared. *Check* runs the whole prerequisite chain first and
  names the part that is missing instead of leaving you with a PkgTool abort.
- **Install what you built**: the build's package is served to the console and installed by the
  console's own installer, the same route the PKG manager uses — nothing is copied to the PS4 by
  hand.
- **Payloads and feedback**: *Send payload…* pushes any `.bin`/`.elf` to GoldHEN's BinLoader, and
  *Read kernel log* reads `printf_debug` output off port 3232 for ten seconds.
- **Console app (live screen + buttons)**: an app built with the dev channel serves the frame it
  just drew over TCP 3233 and accepts button taps, so *Connect*, *Up*, *Down*, *Cross*, *Circle* and
  *Screenshot* drive and photograph the real UI from here. Each tap returns the app's state and
  writes a PNG into `dev-shots/` beside the config file. A console without such an app simply
  reports that it could not connect; nothing else on the page depends on it.
- All of it lives in `devtools.py` (standard library only, no Tkinter): `check_toolchain`,
  `build_project`, `newest_pkg`, `push_payload`, `capture_klog`, `AppControl`.

**Comforts**
- Dark, minimal flat theme built with the standard library (no Qt, no pip).
- All network and file work runs on background threads — the window never freezes, transfers
  show progress in the status bar and every hiccup is logged (*Show log*). A dropped connection
  is re-established automatically and the command retried.
- *Find my PS4 on the network* scans your subnet for an open FTP port and fills the IP in.
- *Open local …* / *Save copy …* to edit a `plugins.ini` offline.

## Getting started

1. On the PS4: run GoldHEN and enable **Enable FTP Server** (and **Enable PayLoader Server** if
   you want payload features) in **Settings → GoldHEN → Server Settings** — see
   [PS4 jailbreak settings](#ps4-jailbreak-settings).
2. Run `python3 ps4_manager.py`.
3. In **Settings** type your PS4's IP (the address shown on the console), press
   **Find my PS4 on the network** if you don't know it, then **Save & connect**.
   Default port `2121`, user `anonymous`, empty password — that's what GoldHEN expects.
4. Next time the app starts it connects by itself — that is the *Saved PS4* card working. If it ever
   stops, check that **Connect automatically on startup** is still on there.

Typical paths (the defaults):

| What | Path on the PS4 |
| --- | --- |
| plugins.ini | `/data/GoldHEN/plugins.ini` |
| plugins | `/data/GoldHEN/plugins/` |
| Java instances | `/data/orbis-jdk/launcher/instances/` — one folder per instance |
| Java mods | `/data/orbis-jdk/launcher/instances/<id>/game/mods/` |
| Shader packs | `/data/orbis-jdk/launcher/instances/<id>/game/shaderpacks/` |

> GoldHEN reads `plugins.ini` when it starts, so restart GoldHEN (or at least the game) after
> changing something.

## Requirements

- Python 3.8 or newer with Tkinter. **There is nothing to `pip install`.**
  The one optional extra is `tkinterdnd2`, and only for dragging files onto the window; the app
  offers to install it once, with a question first, and works without it.
- `.jar`, `.zip` and `.tar.*` need nothing. `.rar` and `.7z` are unpacked with whatever the
  machine has (`7z`, `7zz`, `7za`, `bsdtar` or `unrar`) — when none is installed the app says
  which one to get instead of failing silently. A `.mrpack` is downloaded from Modrinth, so it
  needs internet access on this PC.
- If your Python is missing Tkinter (some Linux distros ship it separately) the script offers to
  install it for you on first run (`apt`/`dnf`/`yum`/`zypper`/`pacman`/`apk`/`brew`, asking for
  your password via `sudo`), then restarts itself. Use `--no-install` to disable that.

## Command line

```
python3 ps4_manager.py [--host 192.168.1.50] [--port 2121] [--ini /data/GoldHEN/plugins.ini]
                       [--local plugins.ini] [--no-connect] [--no-install] [--version]
```

## Files it creates

| File | Purpose |
| --- | --- |
| `ps4_manager_config.json` | your saved FTP settings (delete it to start over) |
| `backups/plugins-<timestamp>.ini` | automatic backups of plugins.ini |
| `title_cache.json` | title id → game name cache |

`mc_mods.py` is the Minecraft Java tool's back end (reading mod jars, unpacking archives,
downloading a `.mrpack`, finding the launcher's instances and their `mods/` folders); it has
no Tkinter in it and no state of its own.

They live next to the script (falling back to `~/.config/ps4_plugin_manager/` if that folder is
not writable).

## Tests

The two test suites (`test_ps4_manager.py` for the offline half, `test_live_ps4.py` against a real
console) are deliberately **not part of this repository** — the app runs without them — and are
kept next to the app on the machine it was developed on. Nothing in `ps4_manager.py` or
`pkg_manager.py` imports them.

The app carries its own sanity check instead, which needs nothing but Python:

```bash
python3 ps4_manager.py --selftest     # builds the whole UI once and exits
```

Run it after editing to confirm the window still comes up; it shows nothing on screen.

## Notes / troubleshooting

- *Connection refused / timed out* — the FTP server in GoldHEN must be enabled, the PS4 and PC
  must be on the same network, and the IP must be the one the console reports.
- *`=true` / `=false`* is understood by GoldHEN 2.3 and newer. Older builds just load every
  listed plugin; disabling then means removing the line.
- Console folders that contain images/`param.sfo` may not be readable over FTP (GoldHEN answers
  `550`); game names fall back to the title id and nothing else breaks.
- Big files: GoldHEN's FTP reports the size of files of 4 GiB and above modulo 4 GiB (a known
  GoldHEN bug), so a complete 5 GiB upload can look short. The PKG manager accounts for this and
  does not send such a file again; verification still hashes it byte for byte.
- *“Installer not running” in the PKG manager* — the console-side service on port 12800 is not up.
  If you left an installer payload in `payloads/` the manager already sent it, and the log says
  whether BinLoader accepted it (see the payload-server notes above); otherwise press **How to set
  it up** there: install the *Remote Package Installer* homebrew once (title id `FLTZ00003`, a store
  build — flatz's GitHub has the source and building it needs the private PS4 SDK) and start it
  before a transfer. Sending/deleting `.pkg` files on the console keeps working without it.
- *“Installer busy” in the PKG manager* — the port is open but the service did not answer in time,
  so it is running, not missing: Remote Package Installer handles its API and its transfers on one
  thread and goes quiet for the length of a download. Progress picks up again when it answers; an
  install request that timed out may still have been accepted, so check the PS4's notifications and
  refresh the installed list before sending it again.
- *“Unable to set up prerequisites” when installing from this PC* — the console could not fetch
  the package from this PC at all: its connection was dropped before a single byte arrived on the
  package server, which is what a PC firewall that denies incoming traffic by default (ufw, Windows
  Defender) does. Allow incoming TCP on the package-server port — 9898 normally, or the port the log
  names when it had to take another — from the console's address only, and press Install again. The
  game file and the URL are fine in this case; sending the package over FTP to `/data/pkg` and
  installing it on the console itself is the route that needs no inbound connection.
- *No “PS4 Manager connected” notification on the console* — first, that switch is **off by
  default**; turn it on in the Payload server card. It also needs GoldHEN's BinLoader (the payload
  server pill says whether that is up), and the log names the reason when it cannot send, e.g.
  *Notification skipped: …/payloads/notify.elf is missing*. If the log says the payload **was**
  sent and GoldHEN reports the payload as launched but nothing appears, that is a loader-side
  limitation of that build — a payload-sent notification is not rendered there, and no payload can
  change that (the SDK's own reference sample behaves the same way).
- *The package installer stops part-way with a download error* — the `.pkg` on the console is
  usually short. A send over GoldHEN's FTP that hiccups can leave a truncated file behind, so the
  upload now rewinds and starts over, the file is read back and hash-checked against the local copy,
  and *Send a folder …* replaces a file that is smaller than the local one instead of skipping it.
  It is then read back and hash-checked, and a copy that does not match is repaired automatically by
  removing it and sending it again (the log shows "Auto repair: …" lines). Only if that fails twice
  is the send reported as failed. Keep free space for the package *and* the installed game. For
  a big game, *Install from this PC* streams it over HTTP instead and needs no copy on the console
  at all.
- *The console never starts downloading* — the PS4 has to reach your PC on the port shown in the
  PKG manager.
  If a firewall is up, allow that port (`sudo ufw allow 9898/tcp`). One transfer at a time: the
  console's downloader queues the rest.
