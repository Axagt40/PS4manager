"""Homebrew build + deploy helpers.

The app already installs packages; this module is the other half - getting a
package to exist in the first place - plus the two feedback channels a PS4
gives you from a PC: the console's kernel log and the payload server.

Everything here is standard library only and tkinter-free, so it can be tested
without starting the UI.  The pieces:

* :func:`check_toolchain`  - is an OpenOrbis toolchain usable from this PC?
  (clang + lld on PATH, ``link.x``/``include``/``lib`` present, ``PkgTool.Core``
  able to run - which on a bare Linux box needs libtinfo5/libssl1.1 and the
  .NET invariant-culture switch).
* :func:`build_project`    - runs ``make`` in a project folder with the right
  environment and returns the ``.pkg`` that appeared.
* :func:`newest_pkg`       - the package a build just produced.
* :func:`push_payload`     - hand an ELF to GoldHEN's BinLoader.
* :func:`capture_klog`     - read ``printf_debug`` output off port 3232, which
  is how a payload reports what it saw.
"""
from __future__ import annotations

import os
import socket
import struct
import subprocess
import sys
import threading
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

KLOG_PORT = 3232
PAYLOAD_PORT = 9090
APP_PORT = 3233
LINK_PORT = 3234
BUILD_TIMEOUT = 1800.0
PKGTOOL_BY_OS = {"linux": "linux/PkgTool.Core", "darwin": "macos/PkgTool.Core",
                 "win32": "windows/PkgTool.Core"}

LineSink = Callable[[str], None]


# ---------------------------------------------------------------------------
# toolchain
# ---------------------------------------------------------------------------

@dataclass
class ToolchainCheck:
    ok: bool = False
    lines: List[str] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)

    def summary(self) -> str:
        if self.ok:
            return "Toolchain looks usable."
        if not self.problems:
            return "Toolchain could not be checked."
        return self.problems[0]


def pkgtool_path(toolchain: Path, platform: Optional[str] = None) -> Path:
    name = PKGTOOL_BY_OS.get(platform or sys.platform, "linux/PkgTool.Core")
    return Path(toolchain) / "bin" / name


def build_env(toolchain: Path, clang_bin: Optional[Path] = None,
              libs_dir: Optional[Path] = None,
              base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Environment a PS4 build needs, on top of the caller's own.

    ``DOTNET_SYSTEM_GLOBALIZATION_INVARIANT`` is set because the bundled
    ``PkgTool.Core`` aborts with "Couldn't find a valid ICU package" on distros
    without ICU 6x - the invariant switch is the supported way to run without it.
    """
    env = dict(base if base is not None else os.environ)
    env["OO_PS4_TOOLCHAIN"] = str(toolchain)
    if clang_bin:
        env["PATH"] = str(clang_bin) + os.pathsep + env.get("PATH", "")
    if libs_dir:
        env["LD_LIBRARY_PATH"] = str(libs_dir) + os.pathsep + env.get("LD_LIBRARY_PATH", "")
    env.setdefault("DOTNET_SYSTEM_GLOBALIZATION_INVARIANT", "1")
    return env


def _run(cmd: List[str], env: Dict[str, str], timeout: float = 20.0) -> str:
    try:
        done = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return ""
    except subprocess.TimeoutExpired:
        return ""
    return (done.stdout or done.stderr or "").strip()


def check_toolchain(toolchain: Path, clang_bin: Optional[Path] = None,
                    libs_dir: Optional[Path] = None, progress: Optional[LineSink] = None) -> ToolchainCheck:
    """Check every moving part a build needs, in the order a build hits them."""
    check = ToolchainCheck()
    toolchain = Path(toolchain) if toolchain else Path("")
    env = build_env(toolchain, clang_bin, libs_dir)

    def note(text: str) -> None:
        check.lines.append(text)
        if progress:
            progress(text)

    if not toolchain or not toolchain.is_dir():
        check.problems.append(f"Toolchain folder not found: {toolchain}")
        return check
    for needed in ("include", "lib", "link.x"):
        if not (toolchain / needed).exists():
            check.problems.append(f"The toolchain folder has no {needed} - is this an OpenOrbis toolchain?")

    clang = _run(["clang", "--version"], env)
    if clang:
        note(f"clang: {clang.splitlines()[0]}")
    else:
        check.problems.append("clang is not on PATH (install clang, or point PATH at an LLVM build).")
    lld = _run(["ld.lld", "--version"], env)
    if lld:
        note(f"ld.lld: {lld.splitlines()[0]}")
    else:
        check.problems.append("ld.lld is not on PATH (install lld / point PATH at an LLVM build).")

    pkgtool = pkgtool_path(toolchain)
    if not pkgtool.is_file():
        check.problems.append(f"{pkgtool} is missing from the toolchain.")
    else:
        glued = _run([str(pkgtool), "sfo_new", os.devnull], env)
        if "Couldn't find a valid ICU package" in glued:
            check.problems.append(
                "PkgTool.Core cannot start: no usable ICU. Set "
                "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1 (this app sets it for you).")
        elif "No usable version of libssl" in glued:
            check.problems.append(
                "PkgTool.Core cannot start: it needs OpenSSL 1.1 (libssl.so.1.1 / "
                "libcrypto.so.1.1). Install libssl1.1 or point the extra libraries "
                "field at a folder that has them.")
        else:
            note("PkgTool.Core starts.")

    check.ok = not check.problems
    return check


# ---------------------------------------------------------------------------
# building
# ---------------------------------------------------------------------------

@dataclass
class BuildResult:
    ok: bool = False
    pkg: Optional[Path] = None
    returncode: int = 0
    message: str = ""


def newest_pkg(project: Path, since: float = 0.0) -> Optional[Path]:
    """The newest ``.pkg`` in a project folder, optionally only newer than ``since``."""
    project = Path(project)
    found: List[Path] = []
    for path in project.glob("*.pkg"):
        try:
            if path.stat().st_mtime + 1.0 >= since:
                found.append(path)
        except OSError:
            continue
    if not found:
        return None
    return max(found, key=lambda p: p.stat().st_mtime)


def build_project(project: Path, env: Dict[str, str], on_line: Optional[LineSink] = None,
                  timeout: float = BUILD_TIMEOUT,
                  stop: Optional[threading.Event] = None) -> BuildResult:
    """Run ``make`` in ``project`` and report the package it produced.

    The make output is streamed line by line, because that is where a missing
    library or a ``PkgTool`` failure shows up - the exit code alone never says
    which one it was.
    """
    project = Path(project)
    if not (project / "Makefile").is_file():
        return BuildResult(False, None, 0, f"No Makefile in {project}")
    started = time.monotonic()
    cmd = ["make", "--no-print-directory", "-C", str(project)]
    result = BuildResult()
    lines: List[str] = []
    try:
        proc = subprocess.Popen(cmd, cwd=str(project), env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1)
    except OSError as exc:
        return BuildResult(False, None, 0, f"Could not start make: {exc}")

    def pump() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            text = line.rstrip("\n")
            lines.append(text)
            if on_line:
                on_line(text)

    pump_thread = threading.Thread(target=pump, name="build-output", daemon=True)
    pump_thread.start()
    deadline = started + timeout
    killed = False
    while proc.poll() is None:
        if stop is not None and stop.is_set():
            proc.kill()
            killed = True
            break
        if time.monotonic() > deadline:
            proc.kill()
            killed = True
            break
        time.sleep(0.1)
    pump_thread.join(timeout=5)
    result.returncode = proc.returncode or 0
    result.pkg = newest_pkg(project, started) or newest_pkg(project)
    if killed:
        result.message = "Build stopped."
    elif result.returncode != 0:
        tail = [l for l in lines if "error" in l.lower()][-1:] or lines[-1:]
        result.message = f"make failed ({result.returncode}): " + (" ".join(tail) or "no output")
    elif result.pkg is None:
        result.message = "make finished but produced no .pkg"
    else:
        result.ok = True
        result.message = f"Built {result.pkg.name}"
    return result


# ---------------------------------------------------------------------------
# console feedback
# ---------------------------------------------------------------------------

def push_payload(host: str, payload: Path, port: int = PAYLOAD_PORT,
                 timeout: float = 15.0, progress: Optional[LineSink] = None) -> str:
    """Send an ELF/bin to GoldHEN's BinLoader; returns whatever it answered."""
    data = Path(payload).read_bytes()
    if not data:
        raise OSError(f"{payload} is empty")
    with socket.create_connection((host, int(port)), timeout=timeout) as sock:
        sock.settimeout(1.5)
        banner = b""
        try:
            banner = sock.recv(512)
        except socket.timeout:
            pass
        sock.settimeout(timeout)
        sock.sendall(data)
        reply = b""
        try:
            reply = sock.recv(512)
        except socket.timeout:
            pass
    text = (banner + b" " + reply).decode("utf-8", "replace").strip()
    if progress:
        progress(f"Sent {Path(payload).name} ({len(data)} bytes) to {host}:{port}")
        if text:
            progress(text[:200])
    return text


def _write_png(path: Path, width: int, height: int, rows: List[bytes]) -> Path:
    """Minimal RGB PNG writer - no Pillow, because this app has no dependencies."""
    raw = b"".join(b"\x00" + bytes(row) for row in rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    blob = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))
    path = Path(path)
    path.write_bytes(blob)
    return path


def bmp_to_png(data: bytes, path: Path) -> Path:
    """Turn an uncompressed SDL BMP into a PNG (no image library needed)."""
    if data[:2] != b"BM":
        raise OSError("not a BMP")
    offset = struct.unpack_from("<I", data, 10)[0]
    width, height = struct.unpack_from("<ii", data, 18)
    bpp = struct.unpack_from("<H", data, 28)[0]
    if bpp not in (24, 32):
        raise OSError(f"unsupported BMP depth {bpp}")
    step = bpp // 8
    row_size = ((width * step + 3) // 4) * 4
    bottom_up = height > 0
    height = abs(height)
    rows: List[bytes] = []
    for y in range(height):
        src = offset + (height - 1 - y if bottom_up else y) * row_size
        line = data[src:src + width * step]
        rgb = bytearray(width * 3)
        rgb[0::3] = line[2::step]
        rgb[1::3] = line[1::step]
        rgb[2::3] = line[0::step]
        rows.append(bytes(rgb))
    return _write_png(Path(path), width, height, rows)


def capture_klog(host: str, seconds: float = 10.0, on_line: Optional[LineSink] = None,
                 port: int = KLOG_PORT, stop: Optional[threading.Event] = None) -> int:
    """Read the console's kernel log for ``seconds``; returns the line count.

    A payload that reports through ``printf_debug`` shows up here, which is the
    only live feedback a payload can give without drawing on the screen.
    """
    count = 0
    deadline = time.monotonic() + seconds
    with socket.create_connection((host, int(port)), timeout=5) as sock:
        sock.settimeout(1.0)
        buffer = b""
        while time.monotonic() < deadline:
            if stop is not None and stop.is_set():
                break
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                text = line.decode("utf-8", "replace").rstrip("\r")
                if text:
                    count += 1
                    if on_line:
                        on_line(text)
    return count


# ---------------------------------------------------------------------------
# the app's extended channel ("PS4 Manager link")
# ---------------------------------------------------------------------------

class _Patched:
    """Live patch: repair a running app's own state without reinstalling it.

    The commands are ``patch status``, ``patch boost|link on|off``, ``patch
    reset`` and ``patch reload``. Both of the app's channels answer them, so a
    stuck switch, a manager link that will not open, or an app that read the
    console wrong can be fixed from here while it keeps running - the app sends
    the change through the same code its on-screen rows use, so its log and its
    screen end up agreeing with what was asked. Nothing here writes a clock, a
    package or a console file; the app only repairs its own state.
    """

    def _line(self, text: str) -> str:  # provided by the class this is mixed into
        raise NotImplementedError

    def patch_status(self) -> str:
        return self._line("patch status")

    def patch_boost(self, on: bool) -> str:
        return self._line("patch boost " + ("on" if on else "off"))

    def patch_link(self, on: bool) -> str:
        return self._line("patch link " + ("on" if on else "off"))

    def patch_reset(self) -> str:
        """Both switches off, selection back on row 0."""
        return self._line("patch reset")

    def patch_reload(self) -> str:
        """Re-read the console's firmware and where the session flags live."""
        return self._line("patch reload")


class LinkClient(_Patched):
    """The wider channel an app opens when *PS4 Manager link* is switched on.

    It is separate from :class:`AppControl` on purpose: the plain screen/keys
    channel is always there, and this one exists only while the person has the
    switch on. It can save the screen to a BMP on the console, hand back the
    app's own log, launch an installed title, and install a .pkg that is already
    on the console (the manager uploads it over FTP first).
    """

    def __init__(self, host: str, port: int = LINK_PORT, timeout: float = 15.0) -> None:
        self.host = host
        self.sock = socket.create_connection((host, int(port)), timeout=timeout)
        self.sock.settimeout(timeout)
        self.reader = self.sock.makefile("rb")

    def close(self) -> None:
        try:
            self.reader.close()
        finally:
            self.sock.close()

    def __enter__(self) -> "LinkClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _line(self, text: str) -> str:
        self.sock.sendall((text + "\n").encode("ascii"))
        reply = self.reader.readline()
        if not reply:
            raise OSError("the app closed the link")
        return reply.decode("utf-8", "replace").strip()

    def hello(self) -> str:
        return self._line("hello")

    def state(self) -> Dict[str, int]:
        reply = self._line("state")
        values: Dict[str, int] = {}
        for part in reply.split()[1:]:
            key, _, value = part.partition("=")
            if value.lstrip("-").isdigit():
                values[key] = int(value)
        return values

    def tap(self, key: str) -> str:
        return self._line("tap " + key)

    def launch(self, title_id: str) -> str:
        """Ask the console to start an installed title; returns the app's line."""
        return self._line("launch " + title_id)

    def install(self, pkg_path: str) -> str:
        """Install a .pkg that already sits on the console's filesystem."""
        return self._line("install " + pkg_path)

    def log_tail(self) -> str:
        """The last few KB of the app's own log."""
        self.sock.sendall(b"log\n")
        header = self.reader.readline().decode("utf-8", "replace").split()
        if not header or header[0] != "LOG":
            raise OSError("unexpected log header: " + " ".join(header))
        return self.reader.read(int(header[1])).decode("utf-8", "replace")

    def screen(self, fetch: Callable[[str], bytes], path: Path) -> str:
        """Save the app's current screen to a BMP on the console, then pull it.

        ``fetch`` is whatever reads a console file (the manager's FTP client), so
        this module stays free of FTP details and of any image library.
        """
        remote = self._line("screen")
        if not remote.startswith("OK "):
            raise OSError(remote)
        bmp_path = remote[3:].strip()
        bmp = fetch(bmp_path)
        bmp_to_png(bmp, Path(path))
        return bmp_path


# ---------------------------------------------------------------------------
# driving the console app
# ---------------------------------------------------------------------------

class AppControl(_Patched):
    """Drive a running homebrew app and look at what it drew.

    The app side is a small TCP server (port 3233): one line per command, a
    ``FRAME`` header followed by raw pixels for a screenshot, and synthetic
    key taps. That is what makes UI testing from here real instead of a guess -
    you press Cross on the console once, then everything else is done here.
    """

    def __init__(self, host: str, port: int = APP_PORT, timeout: float = 8.0) -> None:
        self.host = host
        self.sock = socket.create_connection((host, int(port)), timeout=timeout)
        self.sock.settimeout(timeout)
        self.reader = self.sock.makefile("rb")

    def close(self) -> None:
        try:
            self.reader.close()
        finally:
            self.sock.close()

    def __enter__(self) -> "AppControl":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _line(self, text: str) -> str:
        self.sock.sendall((text + "\n").encode("ascii"))
        reply = self.reader.readline()
        if not reply:
            raise OSError("the app closed the control connection")
        return reply.decode("utf-8", "replace").strip()

    def hello(self) -> str:
        return self._line("hello")

    def state(self) -> Dict[str, int]:
        """``{"boost": 0|1, "sel": row}`` for the app's current screen."""
        reply = self._line("state")
        values: Dict[str, int] = {}
        for part in reply.split()[1:]:
            key, _, value = part.partition("=")
            values[key] = int(value)
        return values

    def tap(self, key: str) -> Dict[str, int]:
        """Press a button in the app: up, down, cross, circle."""
        reply = self._line("tap " + key)
        if not reply.startswith("OK"):
            raise OSError(reply)
        values: Dict[str, int] = {}
        for part in reply.split()[1:]:
            name, _, value = part.partition("=")
            values[name] = int(value)
        return values

    def save_shot(self) -> str:
        """Ask the app to dump a BMP next to its log (readable over FTP)."""
        return self._line("shot")

    def frame(self) -> Dict[str, object]:
        """One rendered frame: width, height, pitch, bgra bytes and format name."""
        self.sock.sendall(b"frame\n")
        header = self.reader.readline().decode("utf-8", "replace").split()
        if not header or header[0] != "FRAME" or len(header) < 5:
            raise OSError("unexpected frame header: " + " ".join(header))
        width, height, bpp, size = (int(header[1]), int(header[2]),
                                    int(header[3]), int(header[4]))
        fmt = header[5] if len(header) > 5 else ""
        data = self.reader.read(size)
        if len(data) != size:
            raise OSError(f"short frame: {len(data)} of {size} bytes")
        return {"width": width, "height": height, "bpp": bpp, "pitch": size // height,
                "format": fmt, "pixels": data}

    def snapshot(self, path: Path) -> Path:
        """Render a frame and write it as a PNG on this PC."""
        shot = self.frame()
        width, height = int(shot["width"]), int(shot["height"])
        pitch = int(shot["pitch"])
        pixels = shot["pixels"]
        assert isinstance(pixels, bytes)
        bpp = int(shot["bpp"])
        if bpp != 4:
            raise OSError(f"unsupported pixel depth {bpp} ({shot['format']})")
        rows: List[bytes] = []
        for y in range(height):
            line = pixels[y * pitch:y * pitch + width * 4]
            rgb = bytearray(width * 3)
            rgb[0::3] = line[2::4]
            rgb[1::3] = line[1::4]
            rgb[2::3] = line[0::4]
            rows.append(bytes(rgb))
        return _write_png(Path(path), width, height, rows)
