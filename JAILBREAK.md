# PS4 jailbreak & GoldHEN settings

PS4 Manager talks to a **jailbroken PS4 running GoldHEN**. This page lists the console-side
GoldHEN settings the app expects, so every page works on the first connect.

> This guide starts from a console where GoldHEN is already running. It does not cover how to
> run the jailbreak itself.

## Quick checklist

| Setting | Where | Default / port | Used for |
| --- | --- | --- | --- |
| GoldHEN running | Console | — | Everything |
| **Enable FTP Server** | Settings → GoldHEN → Server Settings | `2121`, anonymous login, empty password | Plugin tool, Plugin files, Minecraft mods, sending `.pkg` files |
| **Enable PayLoader Server** (BinLoader) | Settings → GoldHEN → Server Settings | `9090` (PS4 Manager also tries `9020` and `9021`) | Payload server pill, connected notification, sending payloads, starting the PKG installer service |
| **KLog Server** | Settings → GoldHEN → Server Settings | `3232` | Homebrew dev → **Read kernel log** |
| **Remote Package Installer** | Homebrew app on the console | `12800` | Installing and uninstalling packages (optional for FTP-only file transfers) |

![GoldHEN Server Settings with FTP and PayLoader enabled](screenshots/goldhen-server-settings.jpg)

*GoldHEN → Settings → Server Settings: **Enable FTP Server** and **Enable PayLoader Server** are
both ticked. KLog Server is optional.*

## Step by step

1. Start GoldHEN on the PS4 and make sure its servers are on.
2. From the PS4 home screen open the top-row **Settings** (gear) → **GoldHEN**.
3. Open **Server Settings**.
4. Turn on **Enable FTP Server**. GoldHEN should say it is listening on port `2121`.
   PS4 Manager's defaults are username `anonymous`, empty password and port `2121`.
5. Turn on **Enable PayLoader Server** (BinLoader). GoldHEN should say it is listening on port
   `9090`. If you want the manager to use payload features, enter the same PS4 address in
   **Settings → Payload server** and keep the payload port at `9090`.
6. Optional: turn on **KLog Server** (port `3232`) if you use **Homebrew dev → Read kernel log**.
7. Back out of GoldHEN and check the PS4 and the computer are on the same network. The console's
   IP address is shown under **Settings → Network → View Connection Status**.
8. Start PS4 Manager and open **Settings**. Fill in the PS4's IP address, FTP port `2121`, user
   `anonymous`, empty password, and press **Save & connect** (or **Find my PS4 on the network**).

The payload server is optional: leave its address empty to keep PS4 Manager on FTP only.

## What each service is used for

### FTP server — port 2121

Everything core works over FTP:

- reading and saving `/data/GoldHEN/plugins.ini`;
- browsing `/data/GoldHEN/plugins/`;
- listing, uploading and deleting files;
- installing, enabling and removing Minecraft mods;
- sending `.pkg` files to the console and reading them back to verify them.

### PayLoader / BinLoader server — port 9090

GoldHEN calls this the **PayLoader Server**; the scene and the app also call it **BinLoader**.
PS4 Manager uses it for:

- the optional **“PS4 Manager connected”** notification (Settings → Payload server);
- **Homebrew dev → Send payload…**;
- letting the PKG manager push an installer payload you placed in `payloads/` to start the
  console-side package installer.

BinLoader is experimental on some GoldHEN builds and accepts one connection at a time. If it
worked once and then stopped answering, switch it off and on again in **Server Settings**.

### KLog server — port 3232

Only needed for **Homebrew dev → Read kernel log**, which reads `printf_debug` output for ten
seconds.

### Remote Package Installer — port 12800

Installing and uninstalling packages is done by a small homebrew service on the console.
PS4 Manager checks for it automatically and shows **Installer ready** when it answers.

- Install the **[Remote Package Installer](https://github.com/flatz/ps4_remote_pkg_installer)**
  homebrew once (title id `FLTZ00003`; the source needs the private PS4 SDK, so use a built
  package) and start it before a transfer.
- Alternatively, put an installer payload named `rpi.bin`, `rpi.elf`, `installer.bin` or
  `installer.elf` into the `payloads/` folder next to the app. With BinLoader on, the PKG manager
  sends it once when port `12800` is dead and waits for the service to answer. The app bundles no
  third-party payload.
- You can still send and delete `.pkg` files over FTP without Remote Package Installer; only
  installing and uninstalling need the service.

## Paths on the console

| What | Default path |
| --- | --- |
| `plugins.ini` | `/data/GoldHEN/plugins.ini` |
| Plugins folder | `/data/GoldHEN/plugins/` |
| Package files sent by PS4 Manager | `/data/pkg/` |
| Minecraft Java instance | `/data/orbis-jdk/launcher/instances/<id>/game/` |
| Minecraft mods | `/data/orbis-jdk/launcher/instances/<id>/game/mods/` |
| Shader packs | `/data/orbis-jdk/launcher/instances/<id>/game/shaderpacks/` |

GoldHEN reads `plugins.ini` when it starts, so restart GoldHEN (or at least the game) after
changing plugins. Plugin enable/disable flags (`=true` / `=false`) need GoldHEN 2.3 or newer.

## Checking GoldHEN's saved settings

GoldHEN stores its server switches in `/data/GoldHEN/config.ini`. With FTP on, the relevant
entries look like this:

```ini
[FTPServer]
Enabled = 1

[BinLoader]
Enabled = 1
```

If PS4 Manager says **Payload no reply** or **Installer not running**, check those values and
re-check **Server Settings** in GoldHEN. If you changed something on the console, press **Check
console** in the PKG manager or reconnect from PS4 Manager's header.

## Troubleshooting

- **Connection refused / timed out** — FTP is off in GoldHEN, the console is on a different
  network, or the saved IP changed.
- **Payload no reply** — **Enable PayLoader Server** is off or wedged; toggle it in **Server
  Settings**.
- **Installer not running** — port `12800` is not listening. Start Remote Package Installer, or
  put an installer payload in `payloads/` and reconnect.
- **Installer busy** — the service is running but went quiet during a transfer. Its API and its
  downloads share one thread; wait for the current transfer to finish and check the console's
  notifications before retrying.
- **Install from this PC does nothing** — the PS4 cannot reach the computer's package server
  port (`9898` by default). Allow that TCP port from the console's IP in the computer's firewall.
- **Plugin changes do not take effect** — restart GoldHEN or the game so it reloads `plugins.ini`.
