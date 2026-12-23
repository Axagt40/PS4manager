"""PKG Manager -- install, remove and move .pkg files on a GoldHEN PS4.

Three things live here, none of which need a pip install:

* ``RemoteInstaller``  - the client for the console-side service that actually
  installs packages.  Two exist in the scene and share one port, 12800:

    - **Remote Package Installer** (flatz) - a small homebrew app you install
      on the console once and leave running.  Its HTTP API is documented by the
      author, and this client speaks it: ``/api/install`` with
      ``{"type": "direct", "packages": [url, ...]}`` (also supports a merged
      single file and split packages), ``/api/is_exists``,
      ``/api/uninstall_game`` / ``_patch`` / ``_ac`` / ``_theme``,
      ``/api/get_task_progress`` and the task control calls.
    - the installer payload some PC tools push through GoldHEN's BinLoader.
      Same port, same three install/uninstall endpoints - but this app does not
      ship a third-party payload, so the app tells you to use the first one.

  The console's downloader (``bgft``) fetches the package from *us*: it does a
  plain HTTP GET, plus a ranged GET to read the package header before the
  download starts.  That is why the file goes over HTTP and not over FTP -
  and why :class:`LocalPkgServer` must answer Range requests.

* ``LocalPkgServer``   - serves the chosen ``.pkg`` (or the pieces of one) to
  the console, on the LAN interface that can reach it, behind a random path and
  restricted to the console's address.  Files are exposed under an opaque name
  because a URL that needs escaping breaks the manifest the console builds.

* small helpers        - split-package detection, ``.json`` manifest detection,
  title ids out of file names.

Nothing in here touches tkinter, so it is all unit-testable.
"""
from __future__ import annotations

import hashlib
import http.server
import json
import re
import secrets
import socket
import socketserver
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

RPI_PORT = 12800
DEFAULT_PKG_DIR = "/data/pkg"
DEFAULT_SERVE_PORT = 9898
# The console-side installer this app talks to (documented API, and by far the
# fastest of the two options - see PKG_SETUP_HELP in ps4_manager.py).
# flatz's GitHub holds the source only; the installable build of the app lives
# in the homebrew stores under title id FLTZ00003.
RPI_STORE_URL = "https://pkg-zone.com/details/FLTZ00003"
RPI_SOURCE_URL = "https://github.com/flatz/ps4_remote_pkg_installer"

# The service can also be started without that homebrew app: the PC tools in the
# scene push a small payload through GoldHEN's BinLoader, which leaves the same
# API listening on 12800. This app ships no third-party payload - instead it uses
# one the user drops into payloads/ (any of these names) and starts the service
# with it, on its own, whenever it finds the port dead.
INSTALLER_PAYLOAD_NAMES = ("rpi.bin", "rpi.elf", "installer.bin", "installer.elf")
INSTALLER_START_WAIT = 20.0     # how long the console gets to open the port
INSTALLER_POLL = 0.5            # how often to look while waiting
# Progress reads are the one call made on a timer, so their timeout has to be
# short: a console that is busy must not freeze the progress bar for ten
# seconds at a time.
PROGRESS_TIMEOUT = 5.0
# /api/install does real work before it answers (it reads the package header
# over HTTP and registers the download with the console), so it gets far more
# time than a plain status call.
INSTALL_TIMEOUT = 45.0

# The console writes hex literals (0x...) into its JSON replies, which is not
# valid JSON - turn them into plain numbers before parsing.
_HEX_LITERAL = re.compile(r"\b0x[0-9a-fA-F]+\b")
_SPLIT_PART = re.compile(r"^(?P<base>.+?)_(?P<part>\d+)\.pkg$", re.IGNORECASE)
# The trailing guard is "not another digit" rather than a word boundary: in a
# real file name the id is followed by "_00", and "_" is a word character.
_TITLE_ID = re.compile(r"\b([A-Z]{4}\d{5})(?!\d)")


class InstallerError(RuntimeError):
    """The console answered, but refused / was unhappy with the request."""


class InstallerUnavailable(InstallerError):
    """Nothing is listening on the installer port (the one-time setup is missing)."""


class InstallerPrerequisiteError(InstallerError):
    """The console accepted the request but could not start the download.

    Remote Package Installer fetches the package header from the URL it was
    given *before* it answers, so this is what a console that cannot reach the
    PC at all looks like: nothing arrives on the package server and the
    installer gives up with "Unable to set up prerequisites". A firewall
    dropping the connection is the usual reason, not the package file.
    """


class InstallerBusy(InstallerError):
    """The port is open but the service did not answer in time.

    Remote Package Installer serves its API and its own transfers on one
    thread, so it can go silent for a while with a download running. That is
    not the same thing as the service being absent, and must not be reported
    as if it were.
    """


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def local_ip_for(host: str) -> str:
    """The local address the console would reach us on ('' when offline)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((host or "8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return ""
    finally:
        sock.close()


def tcp_reachable(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def find_installer_payload(directory: Path) -> Optional[Path]:
    """The installer payload the user left in payloads/, if there is one.

    First match of :data:`INSTALLER_PAYLOAD_NAMES` wins. A raw ``.bin`` and an
    ELF are both fine: GoldHEN's BinLoader decides from the bytes which it got.
    """
    for name in INSTALLER_PAYLOAD_NAMES:
        candidate = Path(directory) / name
        if candidate.is_file():
            return candidate
    return None


def wait_for_service(probe: Callable[[], bool], timeout: float = INSTALLER_START_WAIT,
                     interval: float = INSTALLER_POLL,
                     sleep: Callable[[float], None] = time.sleep,
                     clock: Callable[[], float] = time.monotonic) -> bool:
    """Poll ``probe`` until it answers true or the time runs out.

    ``sleep`` and ``clock`` are parameters so tests can run the whole wait
    without spending real time on it.
    """
    deadline = clock() + max(0.0, float(timeout))
    while True:
        if probe():
            return True
        if clock() >= deadline:
            return False
        sleep(interval)


def looks_like_manifest(url: str) -> bool:
    """A CDN/reference package: RPI downloads the JSON itself and follows it."""
    return urllib.parse.urlparse(url.strip()).path.lower().endswith(".json")


def title_id_from_name(name: str) -> Optional[str]:
    """Pull a PS4 title id (CUSA12345, and homebrew ids like ABCD00001) out of a name."""
    match = _TITLE_ID.search((name or "").upper())
    return match.group(1) if match else None


# A package carries its content id (``IV0000-CUSA00001_00-...``) in the clear
# right after its 0x30-byte header, which is how the console knows what it is
# installing before it downloads anything.
PKG_CONTENT_ID_OFFSET = 0x40
PKG_CONTENT_ID_SIZE = 0x30


def title_id_from_pkg(path) -> Optional[str]:
    """The title id inside a package file's own header, or ``None``.

    Used to ask the console whether a finished download really became an
    installed title - a package picked from this PC may have any file name, so
    the header is more reliable than the name.
    """
    try:
        with open(path, "rb") as handle:
            handle.seek(PKG_CONTENT_ID_OFFSET)
            raw = handle.read(PKG_CONTENT_ID_SIZE)
    except OSError:
        return None
    text = raw.split(b"\x00", 1)[0].decode("ascii", "replace").strip()
    return title_id_from_name(text)


def split_package_parts(path: Path) -> List[Path]:
    """All pieces of a split package, in order.

    A merged upload is one file; a split one is ``name_0.pkg``, ``name_1.pkg``
    ... and the installer needs every piece, in order, in one request.
    """
    path = Path(path)
    match = _SPLIT_PART.match(path.name)
    if not match or not path.is_file():
        return [path]
    base, folder = match.group("base"), path.parent
    parts: List[Tuple[int, Path]] = []
    try:
        candidates = list(folder.iterdir())
    except OSError:
        return [path]
    for candidate in candidates:
        found = _SPLIT_PART.match(candidate.name)
        if found and found.group("base").lower() == base.lower() and candidate.is_file():
            parts.append((int(found.group("part")), candidate))
    if not parts:
        return [path]
    parts.sort(key=lambda item: item[0])
    first = parts[0][0]
    if [index for index, _ in parts] != list(range(first, first + len(parts))):
        # a hole in the sequence - only send the file the user actually asked for
        return [path]
    return [item for _, item in parts]


def download_to_pc(url: str, dest: Path, progress: Optional[Callable[[int, int], None]] = None,
                   timeout: float = 60.0) -> Path:
    """Fetch a link on this PC, for the console builds that refuse the link itself.

    Some installer builds only accept ``http://`` package links and answer a
    ``https://`` one with ``Unexpected element value of parameter 'packages'``.
    The console cannot fetch such a file on its own, so it is downloaded here
    and then served to it by :class:`LocalPkgServer`.
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "PS4Manager"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            total = int(reply.headers.get("Content-Length") or 0)
            done = 0
            with open(dest, "wb") as handle:
                while True:
                    block = reply.read(1 << 20)
                    if not block:
                        break
                    handle.write(block)
                    done += len(block)
                    if progress:
                        progress(done, total)
    except Exception as exc:
        try:
            dest.unlink()
        except OSError:
            pass
        raise InstallerError(f"Could not download {url}: {exc}") from exc
    if not dest.stat().st_size:
        raise InstallerError(f"{url} downloaded to an empty file")
    return dest


def _decode_reply(body: str) -> dict:
    """The console's JSON has hex literals and is sometimes not valid JSON."""
    text = _HEX_LITERAL.sub(lambda match: str(int(match.group(0), 16)), body or "")
    try:
        data = json.loads(text)
    except ValueError:
        raise InstallerError(f"The PS4 sent something that is not JSON: {body[:160]!r}")
    if not isinstance(data, dict):
        raise InstallerError(f"Unexpected reply from the PS4: {body[:160]!r}")
    return data


# ---------------------------------------------------------------------------
# Remote installer client
# ---------------------------------------------------------------------------


@dataclass
class InstallTask:
    task_id: int
    title: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class TaskProgress:
    """One reading of an install task.

    The console reports three phases: ``preparing`` (it reads the package
    header), ``downloading`` (it pulls our bytes) and ``installing`` (local
    copy).  ``percent`` is the phase we are in, ``overall`` blends them.
    """

    state: str = "unknown"
    percent: float = 0.0
    transferred: int = 0
    total: int = 0
    detail: str = ""
    error: int = 0
    raw: dict = field(default_factory=dict)

    @property
    def done(self) -> bool:
        return self.state == "done"

    @property
    def finishing(self) -> bool:
        """Downloaded, but the console's copy counter cannot be trusted."""
        return self.state == "finishing"

    @property
    def failed(self) -> bool:
        return self.error != 0 or self.state == "error"


# ---------------------------------------------------------------------------
# BGFT error codes
# ---------------------------------------------------------------------------

# The console's own download/copy service, BGFT, answers a failed install with
# a code rather than a sentence.  These are the ones a package install can
# actually hit: names and CE numbers are from the PS4 dev wiki's error-code
# table, and 0x80990088 from flatz' bgft.h.
BGFT_ERRORS: Dict[int, str] = {
    0x80990004: "the install request was malformed (invalid argument)",
    0x80990006: "the console thinks this content does not need downloading and will not fetch it",
    0x80990007: "the console does not allow an install through this API (API not permitted)",
    0x80990008: "the console's installer hit an internal error - try the install once more",
    0x80990009: "the console rejected the install API id",
    0x8099000A: "the package manifest the console was given is malformed (XML format error)",
    0x8099000B: "the install was cancelled on the console",
    0x80990011: "the console ran out of memory for the install task",
    0x80990014: "the install task id was in the wrong format",
    0x80990015: "this title is already installed, or an install for it is already queued",
    0x80990027: "the console got a bad HTTP status while fetching the package - check the link still works",
    0x80990033: "the link does not end in .pkg, the only file type the console downloads",
    0x80990035: "the console rejected the file name in the link",
    0x80990036: "the HTTPS certificate could not be verified - serve the package over plain http://",
    0x80990038: "the content id inside the package does not match the one the console expects",
    0x80990039: "the PS4 has no free space for this package",
    0x80990055: "the content id inside the package is invalid",
    0x80990060: "the package has an inconsistent number of pieces - a piece of a split package is missing",
    0x80990061: "the package size does not match its own header - the file is truncated or damaged",
    0x80990070: "the package header points at a block that is not in the file - the download is damaged",
    0x80990086: "this title is already downloading on the console - remove the old task first",
    0x80990087: "a disc copy of the same title is installed - delete it before installing this",
    0x80990088: "this exact version of the application is already installed",
    0x80A31000: "the console's application installer was not initialized - restart the console-side installer",
    0x80A31001: "the console's application installer ran out of memory",
    0x80A40029: "the console's process starter says this application is already installed",
    0x80A40048: "the patch package is larger than the console allows",
    0x80B20006: "the console's PlayGo content service was already initialized",
    0x80B20007: "the package is already open on the console",
    0x80B20008: "the package is not open on the console",
    0x80B20009: "the PlayGo handle the console was given is invalid",
    0x80B2000A: "a NULL value reached the console's PlayGo service",
    0x80B2000B: "a size value was invalid for the console's PlayGo service",
    0x80B2000C: "the package's chunk id is invalid - the PlayGo layout does not match",
    0x80B2000D: "a download speed value was invalid for the console's PlayGo service",
    0x80B2000E: "this application does not support PlayGo, so it cannot be installed in chunks",
    0x80B2000F: "the console does not permit that PlayGo operation",
    0x80B20010: "a PlayGo locus value was invalid",
    0x80991400: "the web server answered 400 instead of sending the package",
    0x80991401: "the web server answered 401 (unauthorised) - the link needs a login",
    0x80991402: "the web server answered 402 (payment required)",
    0x80991403: "the web server answered 403 (forbidden) - the link has expired or is not allowed",
    0x80991404: "the web server answered 404 - the package is not at that link any more",
    0x80991405: "the web server answered 405 (method not allowed)",
}


def describe_error(code: int) -> str:
    """One readable sentence for a code the console sent back.

    Unknown codes still say which service refused: a ``0x8099xxxx`` is BGFT
    turning the install down, anything else is reported as-is rather than
    guessed at.
    """
    value = int(code) & 0xFFFFFFFF
    known = BGFT_ERRORS.get(value)
    if known:
        return f"{known} (0x{value:08x})"
    # the three services an install can be turned down by, by their ranges
    for low, high, service in (
        (0x80990000, 0x8099FFFF, "installer"),
        (0x80A30000, 0x80A3FFFF, "application installer"),
        (0x80A40000, 0x80A4FFFF, "process starter"),
        (0x80B20000, 0x80B2FFFF, "PlayGo content service"),
    ):
        if low <= value <= high:
            return (f"the console's {service} stopped with 0x{value:08x}, a code its own "
                    "error list does not name")
    return f"the console answered 0x{value:08x}"


class RemoteInstaller:
    """Client for the console-side installer service on port 12800."""

    def __init__(self, host: str, port: int = RPI_PORT, timeout: float = 10.0,
                 logger: Optional[Callable[[str], None]] = None) -> None:
        self.host = (host or "").strip()
        self.port = int(port)
        self.timeout = float(timeout)
        self.logger = logger
        # set once a reply shows the console reporting local_copy_percent=100
        # before the download finished: from then on that counter says nothing
        self.copy_counter_pinned = False

    # -- plumbing ---------------------------------------------------------
    def _log(self, message: str) -> None:
        if self.logger:
            try:
                self.logger(message)
            except Exception:
                pass

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _post(self, path: str, payload: Optional[dict] = None,
              timeout: Optional[float] = None) -> dict:
        url = f"{self.url}{path}"
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            url, data=data, method="POST" if data is not None else "GET",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(
                    request, timeout=self.timeout if timeout is None else timeout) as response:
                body = response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:  # the service is there and said no
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:400]
            except Exception:
                pass
            raise self._http_error(path, exc.code, detail) from exc
        except InstallerError:
            raise
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise self._busy_error(path, timeout) from exc
            if isinstance(reason, ConnectionRefusedError):
                raise InstallerUnavailable(
                    f"No installer service on {self.host}:{self.port} (connection refused). "
                    "Remote Package Installer is not running.") from exc
            raise InstallerUnavailable(
                f"The installer service on {self.host}:{self.port} could not be reached "
                f"({type(reason).__name__}: {reason}).") from exc
        except (socket.timeout, TimeoutError) as exc:
            # The connection was accepted and then nothing came back: the port
            # is open, the service is simply busy (see InstallerBusy).
            raise self._busy_error(path, timeout) from exc
        except ConnectionRefusedError as exc:
            raise InstallerUnavailable(
                f"No installer service on {self.host}:{self.port} (connection refused). "
                "Remote Package Installer is not running.") from exc
        except OSError as exc:
            raise InstallerUnavailable(
                f"The installer service on {self.host}:{self.port} could not be reached "
                f"({type(exc).__name__}: {exc}).") from exc
        reply = _decode_reply(body)
        self._log(f"{path} -> {json.dumps(reply)[:200]}")
        return reply

    def _http_error(self, path: str, code: int, detail: str) -> InstallerError:
        """Turn the console's failure body into a sentence worth reading.

        The service answers a refused install with a JSON object rather than an
        HTTP status that says anything, and one of those bodies means "I could
        not reach your package server" - which is a PC-side firewall problem,
        not an install problem.
        """
        message = detail
        try:
            data = json.loads(_HEX_LITERAL.sub(lambda m: str(int(m.group(0), 16)), detail or ""))
            if isinstance(data, dict):
                message = str(data.get("error") or data.get("message") or detail)
        except ValueError:
            pass
        if "prerequisite" in (message or "").lower():
            return InstallerPrerequisiteError(
                f"The console could not set up the download: {message.strip()} "
                "It never fetched a byte from this PC, so the PC's firewall is almost certainly "
                "dropping the console's connection - allow incoming TCP connections from the "
                "console to this PC (the port of the link below) and try again.")
        return InstallerError(f"{path}: PS4 answered HTTP {code} {detail}".strip())

    def _busy_error(self, path: str, timeout: Optional[float]) -> "InstallerBusy":
        waited = self.timeout if timeout is None else timeout
        return InstallerBusy(
            f"The installer service on {self.host}:{self.port} did not answer {path} within "
            f"{waited:.0f} s - Remote Package Installer is running but busy with a transfer.")

    # -- capability -------------------------------------------------------
    def probe(self) -> bool:
        """True when something that speaks the installer API is listening.

        Uses ``is_exists`` because it is read-only and cheap - a title id that
        can never exist, so the answer is always ``false``.
        """
        try:
            reply = self._post("/api/is_exists", {"title_id": "NONE00000"})
        except InstallerError:
            return False
        return str(reply.get("status", "")).lower() == "success"

    # -- install ----------------------------------------------------------
    def install_direct(self, urls: Sequence[str]) -> InstallTask:
        urls = [u for u in urls if u]
        if not urls:
            raise InstallerError("No package URL to install.")
        reply = self._post("/api/install", {"type": "direct", "packages": list(urls)},
                           timeout=max(self.timeout, INSTALL_TIMEOUT))
        return self._task_from(reply)

    def install_manifest(self, manifest_url: str) -> InstallTask:
        if not manifest_url:
            raise InstallerError("No manifest URL to install.")
        reply = self._post("/api/install", {"type": "ref_pkg_url", "url": manifest_url},
                           timeout=max(self.timeout, INSTALL_TIMEOUT))
        return self._task_from(reply)

    @staticmethod
    def _task_from(reply: dict) -> InstallTask:
        status = str(reply.get("status", "")).lower()
        task_id = reply.get("task_id")
        if status != "success" or task_id is None:
            code = reply.get("error_code", reply.get("error"))
            reason = (describe_error(code) if isinstance(code, int) else
                      reply.get("message", json.dumps(reply)[:160]))
            raise InstallerError(f"The PS4 refused the install request: {reason}")
        return InstallTask(task_id=int(task_id), title=str(reply.get("title", "")), raw=reply)

    def progress(self, task_id: int) -> TaskProgress:
        """Read one task.

        Three phases, in order: ``preparing`` (the console reads the package
        header off our server), ``downloading`` (``transferred_total`` climbs
        towards ``length_total``) and ``installing`` (``local_copy_percent``,
        what the PS4 shows as "copying").  Any of the counters can be missing,
        so decide from whatever is there.
        """
        reply = self._post("/api/get_task_progress", {"task_id": int(task_id)},
                           timeout=min(self.timeout, PROGRESS_TIMEOUT))
        error = int(reply.get("error", 0) or 0)
        preparing = float(reply.get("preparing_percent", 0) or 0)
        total = int(reply.get("length_total", 0) or 0)
        transferred = int(reply.get("transferred_total", 0) or 0)
        download_pct = (transferred * 100.0 / total) if total else 0.0
        got_everything = bool(total) and transferred >= total
        # The console sends local_copy_percent=100 from the very first poll,
        # before a byte has downloaded (seen with length_total=0), so the copy
        # counter is only believed once the download has actually finished -
        # and if it said 100 before that, it is a constant on this build and
        # says nothing even then.
        copy_raw = float(reply.get("local_copy_percent", 0) or 0)
        if copy_raw >= 100 and not got_everything:
            self.copy_counter_pinned = True
        copying = copy_raw if got_everything else 0.0
        if error:
            state, percent = "error", 0.0
            detail = describe_error(error)
        elif got_everything and copying >= 100 and not self.copy_counter_pinned:
            state, percent = "done", 100.0
            detail = "Installed."
        elif got_everything and self.copy_counter_pinned:
            # the download is in, the console is copying - only the title list
            # can say when that really finished
            state, percent = "finishing", 100.0
            detail = "Downloaded - the PS4 is finishing the install."
        elif got_everything:
            state, percent = "installing", copying
            detail = f"Installing on the PS4 — {copying:.0f}%"
        elif download_pct > 0:
            state, percent = "downloading", download_pct
            detail = (f"Downloading to the PS4 — {download_pct:.0f}% "
                      f"({transferred // 1048576} / {total // 1048576} MB)")
        else:
            state, percent = "preparing", preparing
            detail = f"Preparing — {preparing:.0f}%"
        return TaskProgress(state=state, percent=percent, transferred=transferred, total=total,
                            detail=detail, error=error, raw=reply)

    def task_action(self, action: str, task_id: int) -> dict:
        """``start`` / ``stop`` / ``pause`` / ``resume`` / ``unregister``."""
        return self._post(f"/api/{action}_task", {"task_id": int(task_id)})

    # -- uninstall --------------------------------------------------------
    UNINSTALL_TARGETS = {
        "game": ("title_id", "/api/uninstall_game"),
        "patch": ("title_id", "/api/uninstall_patch"),
        "ac": ("content_id", "/api/uninstall_ac"),
        "theme": ("content_id", "/api/uninstall_theme"),
    }

    def uninstall(self, kind: str, value: str) -> dict:
        if kind not in self.UNINSTALL_TARGETS:
            raise InstallerError(f"Unknown uninstall target: {kind}")
        field_name, path = self.UNINSTALL_TARGETS[kind]
        reply = self._post(path, {field_name: value})
        if str(reply.get("status", "")).lower() != "success":
            code = reply.get("error_code", reply.get("error"))
            reason = (describe_error(code) if isinstance(code, int) else
                      json.dumps(reply)[:160])
            raise InstallerError(f"The PS4 refused to uninstall {value}: {reason}")
        return reply

    def is_exists(self, title_id: str) -> Tuple[bool, Optional[int]]:
        reply = self._post("/api/is_exists", {"title_id": title_id})
        exists = str(reply.get("exists", "")).lower() == "true"
        size = reply.get("size")
        return exists, (int(size) if size is not None else None)


@dataclass
class ServiceCheck:
    """What :func:`ensure_installer_running` found out.

    ``busy`` is the third answer there is: the port is open and something
    accepted the connection, it just did not get round to replying. Remote
    Package Installer handles one request at a time, so that is what a console
    in the middle of a transfer looks like - and it is neither ready nor
    missing.
    """

    ready: bool
    busy: bool
    message: str


def ensure_installer_running(installer: "RemoteInstaller",
                             payload: Optional[Path] = None,
                             push: Optional[Callable[[Path], str]] = None,
                             wait: float = INSTALLER_START_WAIT,
                             logger: Optional[Callable[[str], None]] = None
                             ) -> ServiceCheck:
    """Make sure the console's installer service answers, starting it if we can.

    Three steps, each one only when the step before it came up empty: ask the
    service, push the installer payload through GoldHEN's BinLoader, then wait
    for the service to answer.  Returns what happened as a :class:`ServiceCheck`
    and never raises - a console that stays silent is reported, not thrown: the
    caller decides what to say instead, and every step is one line in the log.

    ``payload=None`` means "no payload to start it with" (nothing was dropped
    into payloads/, or it was already tried this session) and ``push`` is
    whatever sends one - the app hands in its BinLoader client, tests hand in a
    lambda, and a payload that will not start the service on this console is
    reported the same way as BinLoader being off.
    """
    def log(message: str) -> None:
        if logger:
            try:
                logger(message)
            except Exception:
                pass

    where = f"{installer.host}:{installer.port}"
    if installer.probe():
        return ServiceCheck(True, False, f"The installer service is already running on {where}.")
    # The API did not answer - but is the port even closed?  If it is open,
    # something is listening there and merely busy, so nothing may be pushed:
    # a payload sent to a working service would only disturb it.
    if tcp_reachable(installer.host, installer.port):
        message = (f"{where} accepts connections but the installer service did not answer - "
                   "Remote Package Installer is running and busy with a transfer.")
        log(message)
        return ServiceCheck(False, True, message)
    if payload is None or push is None:
        return ServiceCheck(False, False,
                            f"Nothing answers on {where}, and there is no installer payload to start "
                            f"it with (payloads/ has none of {', '.join(INSTALLER_PAYLOAD_NAMES)}).")

    log(f"{where} is dead - sending {Path(payload).name} through the payload server.")
    try:
        reply = push(Path(payload))
    except Exception as exc:      # BinLoader off, payload refused, network hiccup
        return ServiceCheck(False, False,
                            f"Nothing answers on {where}, and the installer payload could not be "
                            f"sent: {' '.join(str(exc).split())}")
    if reply:
        log(f"The payload server said: {' '.join(str(reply).split())[:200]}")

    log(f"Waiting for the installer service on {where} ...")
    if wait_for_service(installer.probe, timeout=wait):
        return ServiceCheck(True, False,
                            f"The installer payload started the service on {where} "
                            f"({Path(payload).name}).")
    return ServiceCheck(False, False,
                        f"{Path(payload).name} was sent, but nothing is listening on {where} yet - "
                        "on some GoldHEN builds a payload sent through BinLoader does not start.")


# ---------------------------------------------------------------------------
# Serving the package to the console
# ---------------------------------------------------------------------------


class _PkgServer(http.server.ThreadingHTTPServer):
    """ThreadingHTTPServer without the reverse-DNS lookup done while binding.

    ``http.server``'s ``server_bind()`` calls ``socket.getfqdn()`` - a blocking
    DNS round trip.  On a LAN without a resolver that stalls the whole install
    by seconds before a single byte moves, and the host name it computes is
    never used here.
    """

    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host or "ps4manager"
        self.server_port = port


class _PkgRequestHandler(http.server.BaseHTTPRequestHandler):
    server_version = "PS4ManagerPkg"

    # -- helpers ----------------------------------------------------------
    def _files(self) -> Dict[str, Path]:
        return self.server.files_by_key  # type: ignore[attr-defined]

    def _allowed(self) -> bool:
        allowed = self.server.allow_from  # type: ignore[attr-defined]
        return not allowed or self.client_address[0] in allowed

    def _describe(self) -> str:
        return self.path.split("?", 1)[0]

    def _key_for(self, path: str) -> Optional[Path]:
        token = getattr(self.server, "token", "")
        clean = urllib.parse.unquote(self._describe()).lstrip("/")
        if token and clean.startswith(token + "/"):
            clean = clean[len(token) + 1:]
        return self._files().get(clean)

    def _range(self, size: int) -> Tuple[int, int, bool]:
        header = (self.headers.get("Range") or "").strip()
        if not header.startswith("bytes="):
            return 0, max(0, size - 1), False
        spec = header[len("bytes="):].split(",")[0].strip()
        first, _, last = spec.partition("-")
        try:
            start = int(first) if first else 0
            end = int(last) if last else size - 1
        except ValueError:
            return 0, max(0, size - 1), False
        if start >= size:
            return 0, 0, False
        end = min(end, size - 1)
        if end < start:
            end = size - 1
        return start, end, True

    # -- verbs -------------------------------------------------------------
    def do_HEAD(self) -> None:  # noqa: N802 - http.server naming
        self._serve(head_only=True)

    def do_GET(self) -> None:  # noqa: N802
        self._serve(head_only=False)

    def _serve(self, head_only: bool) -> None:
        if not self._allowed():
            self.send_error(403, "Forbidden")
            return
        target = self._key_for(self.path)
        if target is None:
            self.send_error(404, "Not Found")
            return
        try:
            size = target.stat().st_size
        except OSError:
            self.send_error(404, "Not Found")
            return
        start, end, partial = self._range(size)
        length = max(0, end - start + 1)
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if head_only:
            return
        sent = 0
        try:
            with open(target, "rb") as handle:
                handle.seek(start)
                while sent < length:
                    chunk = handle.read(min(262144, length - sent))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    sent += len(chunk)
                    self.server.note_progress(target.name, sent)  # type: ignore[attr-defined]
        except (BrokenPipeError, ConnectionResetError, OSError):
            # the console closes the socket when it has what it needs
            pass

    def log_message(self, fmt: str, *args) -> None:  # silence the default stderr spam
        pass


class LocalPkgServer:
    """Hand the console a URL for a file that is sitting on this PC.

    The console does the downloading, so the package never has to be copied to
    the console over FTP first - and this server lives only as long as the
    install does.
    """

    def __init__(self, files: Sequence[Path], ip: str, port: int = DEFAULT_SERVE_PORT,
                 allow_from: str = "", logger: Optional[Callable[[str], None]] = None) -> None:
        self.paths = [Path(p) for p in files]
        self.ip = ip
        self.port = int(port)
        self.allow_from = {allow_from} if allow_from else set()
        self.logger = logger
        self.token = secrets.token_hex(4)
        self._server: Optional[http.server.ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.files_by_key: Dict[str, Path] = {}
        self._key_by_path: Dict[str, str] = {}
        self._progress: Dict[str, int] = {}
        self._lock = threading.Lock()
        for path in self.paths:
            resolved = str(Path(path).resolve())
            # an opaque, space-free name on purpose: the console copies the URL
            # into a manifest it builds by hand, so nothing may need escaping
            digest = hashlib.md5(resolved.encode("utf-8")).hexdigest()[:16]
            key = f"{digest}.pkg"
            self.files_by_key[key] = Path(path)
            self._key_by_path[resolved] = key

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        if self._server is not None:
            return
        try:
            server = _PkgServer(("0.0.0.0", self.port), _PkgRequestHandler)
        except OSError:
            # the preferred port is taken - take any free one
            server = _PkgServer(("0.0.0.0", 0), _PkgRequestHandler)
        self.port = server.server_address[1]
        server.files_by_key = self.files_by_key  # type: ignore[attr-defined]
        server.allow_from = self.allow_from  # type: ignore[attr-defined]
        server.token = self.token  # type: ignore[attr-defined]
        server.note_progress = self._note_progress  # type: ignore[attr-defined]
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, name="pkg-http", daemon=True)
        self._thread.start()
        if self.logger:
            self.logger(f"Serving {len(self.paths)} package file(s) on {self.ip}:{self.port}")

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2)

    @property
    def running(self) -> bool:
        return self._server is not None

    # -- urls + progress ---------------------------------------------------
    def url_for(self, path: Path) -> str:
        key = self._key_by_path.get(str(Path(path).resolve()))
        if key is None:
            raise KeyError(str(path))
        return f"http://{self.ip}:{self.port}/{self.token}/{key}"

    def urls(self) -> List[str]:
        return [self.url_for(path) for path in self.paths]

    def _note_progress(self, name: str, sent: int) -> None:
        with self._lock:
            self._progress[name] = max(sent, self._progress.get(name, 0))

    def served(self) -> Dict[str, int]:
        with self._lock:
            return dict(self._progress)

    def served_total(self) -> int:
        with self._lock:
            return sum(self._progress.values())

    def expected_total(self) -> int:
        total = 0
        for path in self.paths:
            try:
                total += path.stat().st_size
            except OSError:
                continue
        return total


# ---------------------------------------------------------------------------
# Console-side package folder (over the app's existing FTP connection)
# ---------------------------------------------------------------------------


def is_pkg_file(entry) -> bool:
    """True for a .pkg (or a piece of one, or a leftover .part/.resume file)."""
    name = getattr(entry, "name", "") or ""
    return name.lower().endswith((".pkg", ".pkg.part", ".pkg.resume"))


def pkg_entries(entries: Iterator) -> List:
    return [entry for entry in entries if is_pkg_file(entry)]
