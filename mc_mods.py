"""Minecraft: Java Edition mods -- drop a mod, it lands in the Roberix instance.

Minecraft on a PS4 used to mean *Bedrock Edition*, where a mod is a pack.  The
console also runs **Minecraft: Java Edition** now, through the Roberix launcher
by Minu Studio (the ``orbis-jdk`` launcher, ``RBXL00001``).  Java mods are a
different world: a mod is a ``.jar`` with metadata inside it, and the *loader*
that instance runs decides which jars it can even see.

Where the launcher keeps things (read off a real console)::

    /data/orbis-jdk/launcher/instances/<instance-id>/game/mods/

``game/`` is that instance's Minecraft game directory - the same folder a PC
launcher would call ``.minecraft`` - so its ``mods/`` folder is where Fabric,
Quilt, Forge and NeoForge look for jars, and where this module puts them.  The
folder does not exist until the launcher has made an instance, so it is found
at install time instead of being assumed, and the instance itself is read for
its Minecraft version and loader so a mod for the wrong one is reported before
it is copied.

"Any format" is taken literally:

    .jar                 a mod (or a mod-loader jar) - copied as it is
    .zip / .mrpack       a modpack or a bundle of jars - the jars inside are used
    .rar / .7z / .tar.*  the same, through whatever extractor the PC already has
    a folder             an unpacked mod, a ``mods/`` folder, or a whole instance

A ``.mrpack`` (Modrinth pack) does not hold the mods themselves - its
``modrinth.index.json`` lists them with download URLs, so those are fetched and
checked against the hash the pack recorded before anything is installed.

Nothing here imports tkinter or the app: it takes any object that looks like
``ps4_manager.Ps4Ftp`` (``listdir``, ``ensure_dir``, ``upload``, ``delete``,
``exists``, ``rename``, ``download``, ``read_text``), so all of it can be tested
against a fake console.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

# --------------------------------------------------------------------------
# Where the launcher keeps an instance
# --------------------------------------------------------------------------

# Roberix (and the launchers built on the same orbis-jdk base) put every
# instance in this folder; the launcher creates it on first start.
INSTANCE_ROOT = "/data/orbis-jdk/launcher/instances"
# Each instance's Minecraft game directory, then the folder every loader reads.
GAME_DIR = "game"
MODS_NAME = "mods"
# Shader packs are not mods: Iris/OptiFine read them from their own folder.
SHADER_NAME = "shaderpacks"
SHADERS_MARKER = "shaders"
# A disabled mod is the same file renamed; every loader ignores it.
DISABLED_SUFFIX = ".disabled"
# Where to look for the loader/version of an instance, relative to the instance.
DEFAULT_LOADER = "unknown"

FABRIC = "fabric"
QUILT = "quilt"
FORGE = "forge"
NEOFORGE = "neoforge"
VANILLA = "vanilla"
UNKNOWN = "unknown"

LOADER_LABELS: Dict[str, str] = {
    FABRIC: "Fabric",
    QUILT: "Quilt",
    FORGE: "Forge",
    NEOFORGE: "NeoForge",
    VANILLA: "Vanilla (no loader)",
    UNKNOWN: "unknown loader",
}

# Which instance metadata file names are read, newest first.
INSTANCE_META_FILES = ("instance.json", "instance.meta.json", "instance.meta",
                       "mmc-pack.json", "instance.cfg")

# A jar's own mod metadata, in the order a loader would look for it.
JAR_META_FILES = ("quilt.mod.json", "fabric.mod.json",
                  "META-INF/neoforge.mods.toml", "META-INF/mods.toml",
                  "mcmod.info")

# Extensions the page accepts, in the file dialog's own words.
ZIP_SUFFIXES = (".zip", ".mrpack", ".mcpack")
TAR_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tbz",
                ".tar.xz", ".txz", ".tar.zst", ".tzst")
RAR_SUFFIXES = (".rar",)
SEVEN_SUFFIXES = (".7z",)
SINGLE_SUFFIXES = (".gz", ".bz2", ".xz")
ARCHIVE_SUFFIXES: Tuple[str, ...] = ZIP_SUFFIXES + TAR_SUFFIXES + RAR_SUFFIXES + \
    SEVEN_SUFFIXES + SINGLE_SUFFIXES

EXTRACT_TIMEOUT = 300.0
DOWNLOAD_TIMEOUT = 120.0

TKDND_FILETYPES = [
    ("Minecraft Java mods and modpacks",
     " ".join(f"*{s}" for s in (".jar", ".zip", ".mrpack", ".rar", ".7z",
                                ".tar", ".gz"))),
    ("Mod jars only", "*.jar"),
    ("All files", "*.*"),
]


class ModError(Exception):
    """Something the user has to act on, written for them."""


class ArchiveError(ModError):
    """A dropped archive could not be opened."""


# --------------------------------------------------------------------------
# Versions and loader rules
# --------------------------------------------------------------------------

_VERSION_RE = re.compile(r"\d+(?:\.\d+){0,3}")


def parse_version(text: str) -> Tuple[int, ...]:
    """``"1.20.1"`` -> ``(1, 20, 1)``; an empty tuple when there is no number."""
    match = _VERSION_RE.search(str(text or ""))
    if not match:
        return ()
    return tuple(int(part) for part in match.group(0).split("."))


def version_text(version: Sequence[int]) -> str:
    return ".".join(str(part) for part in version) if version else ""


def _version_cmp(have: Sequence[int], need: Sequence[int]) -> int:
    width = max(len(have), len(need))
    left = tuple(have) + (0,) * (width - len(have))
    right = tuple(need) + (0,) * (width - len(need))
    return (left > right) - (left < right)


def range_allows(range_text: str, version: str) -> bool:
    """Does a loader version range accept this Minecraft version?

    Handles both spellings mods actually use: Maven intervals
    (``[1.20,1.21)``, Forge/NeoForge) and the comparison lists Fabric writes
    (``>=1.20 <1.21``).  A range that cannot be read is treated as "no
    objection" - a wrong warning is worse than none.
    """
    text = str(range_text or "").strip()
    if not text or text in ("*", "any"):
        return True
    have = parse_version(version)
    if not have:
        return True

    interval = re.match(r"^([\[(])\s*([\d.]+)?\s*,\s*([\d.]+)?\s*([\])])$", text)
    if interval:
        lower, upper = interval.group(2), interval.group(3)
        if lower:
            cmp = _version_cmp(have, parse_version(lower))
            if cmp < 0 or (cmp == 0 and interval.group(1) == "("):
                return False
        if upper:
            cmp = _version_cmp(have, parse_version(upper))
            if cmp > 0 or (cmp == 0 and interval.group(4) == ")"):
                return False
        return True

    clauses = [c for c in re.split(r"[\s,]+", text) if c]
    for clause in clauses:
        match = re.match(r"^(>=|<=|>|<|=|\^|~)?\s*(\d+(?:\.\d+){0,3})$", clause)
        if not match:
            continue
        op = match.group(1) or "="
        need = parse_version(match.group(2))
        cmp = _version_cmp(have, need)
        if op == ">=" and cmp < 0:
            return False
        if op == "<=" and cmp > 0:
            return False
        if op == ">" and cmp <= 0:
            return False
        if op == "<" and cmp >= 0:
            return False
        if op in ("=", "^", "~"):
            # "1.20" means 1.20.x, "1.20.1" means exactly that series
            if tuple(have[:len(need)]) != need:
                return False
    return True


def loader_label(loader: str) -> str:
    return LOADER_LABELS.get(loader, loader or UNKNOWN)


def loader_accepts(instance_loader: str, mod_loader: str) -> bool:
    """Can a jar built for ``mod_loader`` run on an ``instance_loader``?"""
    if not instance_loader or instance_loader == UNKNOWN:
        return True
    if not mod_loader or mod_loader == UNKNOWN:
        return True
    if instance_loader == QUILT and mod_loader == FABRIC:
        return True                   # Quilt runs Fabric mods
    if instance_loader == VANILLA:
        return False                  # no loader, no mods
    return instance_loader == mod_loader


# --------------------------------------------------------------------------
# Reading a jar's own metadata
# --------------------------------------------------------------------------

@dataclass
class ModMeta:
    """What a jar says about itself, read without unpacking it to disk."""

    mod_id: str = ""
    name: str = ""
    version: str = ""
    loader: str = UNKNOWN
    mc_range: str = ""
    mc_versions: List[str] = field(default_factory=list)
    source: str = ""                  # which metadata file it came from
    error: str = ""

    @property
    def label(self) -> str:
        return self.name or self.mod_id or "unnamed mod"


def _json_snippet(data: bytes) -> dict:
    try:
        value = json.loads(data.decode("utf-8", "replace"))
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _fabric_like(meta: dict) -> Tuple[str, str, str, str, List[str]]:
    """(id, name, version, mc range, extra mc versions) from fabric.mod.json."""
    depends = meta.get("depends") if isinstance(meta.get("depends"), dict) else {}
    minecraft = depends.get("minecraft", "")
    versions: List[str] = []
    if isinstance(minecraft, list):
        versions = [str(v) for v in minecraft]
        minecraft = versions[0] if versions else ""
    return (str(meta.get("id") or ""), str(meta.get("name") or ""),
            str(meta.get("version") or ""), str(minecraft or ""), versions)


def _toml_meta(text: str, loader: str) -> ModMeta:
    """Read ``mods.toml`` / ``neoforge.mods.toml``.

    ``tomllib`` is used when the interpreter has it (3.11+); the fallback reads
    the handful of keys this needs, so an older Python still gets a name.
    """
    data: dict = {}
    try:
        import tomllib                                        # type: ignore[import]
        data = tomllib.loads(text)
    except Exception:
        data = {}

    meta = ModMeta(loader=loader, source="META-INF/neoforge.mods.toml"
                   if loader == NEOFORGE else "META-INF/mods.toml")
    mods = data.get("mods") if isinstance(data.get("mods"), list) else []
    first = mods[0] if mods and isinstance(mods[0], dict) else {}
    if first:
        meta.mod_id = str(first.get("modId") or "")
        meta.name = str(first.get("displayName") or "")
        meta.version = str(first.get("version") or "")
    else:
        # A regex fallback: the first modId/displayName/version in the file.
        for key, attr in (("modId", "mod_id"), ("displayName", "name"),
                          ("version", "version")):
            match = re.search(rf'^\s*{key}\s*=\s*"([^"]*)"', text, re.M)
            if match:
                setattr(meta, attr, match.group(1))
    # The minecraft dependency is its own [[dependencies.<modid>]] table.
    for block in re.findall(r"\[\[dependencies\.[^\]]+\]\]((?:(?!\[\[).)*)",
                            text, re.S) or []:
        if re.search(r'modId\s*=\s*"minecraft"', block):
            found = re.search(r'versionRange\s*=\s*"([^"]*)"', block)
            if found:
                meta.mc_range = found.group(1)
            break
    if isinstance(data.get("modLoader"), str) and data["modLoader"]:
        meta.loader = NEOFORGE if data["modLoader"] == "lowcodefml" else loader
    return meta


def read_mod_meta(jar_path: Path) -> ModMeta:
    """Read a jar's loader metadata; never raises for a jar that has none."""
    try:
        with zipfile.ZipFile(jar_path) as archive:
            names = set(archive.namelist())

            def payload(name: str) -> bytes:
                try:
                    return archive.read(name)
                except Exception:
                    return b""

            if "quilt.mod.json" in names:
                raw = _json_snippet(payload("quilt.mod.json"))
                loader_block = raw.get("quilt_loader") if isinstance(
                    raw.get("quilt_loader"), dict) else raw
                depends = loader_block.get("depends") if isinstance(
                    loader_block.get("depends"), dict) else {}
                meta = ModMeta(
                    mod_id=str(loader_block.get("id") or ""),
                    version=str(loader_block.get("version") or ""),
                    loader=QUILT, source="quilt.mod.json")
                detail = loader_block.get("metadata")
                if isinstance(detail, dict):
                    meta.name = str(detail.get("name") or "")
                minecraft = depends.get("minecraft", "")
                if isinstance(minecraft, list):
                    meta.mc_versions = [str(v) for v in minecraft]
                    minecraft = meta.mc_versions[0] if meta.mc_versions else ""
                meta.mc_range = str(minecraft or "")
                return meta
            if "fabric.mod.json" in names:
                mod_id, name, version, mc_range, versions = _fabric_like(
                    _json_snippet(payload("fabric.mod.json")))
                return ModMeta(mod_id=mod_id, name=name, version=version,
                               loader=FABRIC, mc_range=mc_range,
                               mc_versions=versions, source="fabric.mod.json")
            if "META-INF/neoforge.mods.toml" in names:
                return _toml_meta(payload("META-INF/neoforge.mods.toml").decode(
                    "utf-8", "replace"), NEOFORGE)
            if "META-INF/mods.toml" in names:
                return _toml_meta(payload("META-INF/mods.toml").decode(
                    "utf-8", "replace"), FORGE)
            if "mcmod.info" in names:
                raw = _json_snippet(payload("mcmod.info"))
                entries = raw if isinstance(raw, list) else [raw]
                first = entries[0] if entries and isinstance(entries[0], dict) else {}
                return ModMeta(mod_id=str(first.get("modid") or ""),
                               name=str(first.get("name") or ""),
                               version=str(first.get("version") or ""),
                               loader=FORGE, source="mcmod.info")
    except (zipfile.BadZipFile, OSError) as exc:
        return ModMeta(error=str(exc))
    return ModMeta()


# --------------------------------------------------------------------------
# Local planning: whatever was dropped -> jars
# --------------------------------------------------------------------------

@dataclass
class LocalMod:
    """One jar (or shader pack) that is ready to be copied to the console."""

    source: Path
    size: int = 0
    meta: ModMeta = field(default_factory=ModMeta)
    from_: str = ""                   # the file/folder it came out of
    kind: str = "mod"                 # "mod" or "shader"

    @property
    def name(self) -> str:
        return self.source.name

    @property
    def is_shader(self) -> bool:
        return self.kind == "shader"

    @property
    def title(self) -> str:
        return self.meta.label


@dataclass
class RemoteMod:
    """One jar that is already in the instance's mods folder."""

    path: str
    file: str
    enabled: bool = True
    size: int = 0
    mtime: Optional[float] = None
    meta: ModMeta = field(default_factory=ModMeta)

    @property
    def title(self) -> str:
        return self.meta.label if self.meta.mod_id or self.meta.name else \
            Path(self.file).name.replace(DISABLED_SUFFIX, "").rsplit(".jar", 1)[0]

    @property
    def version(self) -> str:
        return self.meta.version

    @property
    def loader(self) -> str:
        return self.meta.loader

    @property
    def enabled_file(self) -> str:
        return self.file[:-len(DISABLED_SUFFIX)] if self.file.endswith(DISABLED_SUFFIX) \
            else self.file


@dataclass
class InstallReport:
    """What one drop did, in words the page can show and the log can keep."""

    target: str = ""
    installed: List[str] = field(default_factory=list)
    shaders: List[str] = field(default_factory=list)
    replaced: List[str] = field(default_factory=list)
    skipped: List[Tuple[str, str]] = field(default_factory=list)
    failed: List[Tuple[str, str]] = field(default_factory=list)
    warnings: List[Tuple[str, str]] = field(default_factory=list)

    def summary(self) -> str:
        bits: List[str] = []
        if self.installed:
            count = len(self.installed) - len(self.shaders)
            if count:
                bits.append(f"installed {count} mod{'s' if count != 1 else ''}")
        if self.shaders:
            count = len(self.shaders)
            bits.append(f"installed {count} shader pack{'s' if count != 1 else ''}")
        if self.replaced:
            bits.append(f"replaced {len(self.replaced)}")
        if self.skipped:
            bits.append(f"{len(self.skipped)} skipped")
        if self.failed:
            bits.append(f"{len(self.failed)} failed")
        return ", ".join(bits) or "nothing to install"

    @property
    def ok(self) -> bool:
        return bool(self.installed or self.replaced) and not self.failed


def human_size(size: Optional[int]) -> str:
    value = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def archive_kind(path: Path) -> str:
    """``zip`` / ``tar`` / ``rar`` / ``7z`` / ``single`` / ``""`` for a file."""
    name = path.name.lower()
    if name.endswith(".jar"):
        return ""                      # a jar is a mod, not an archive to open
    if name.endswith(".mrpack") or name.endswith(ZIP_SUFFIXES):
        return "zip" if zipfile.is_zipfile(path) else "zip"
    if name.endswith(TAR_SUFFIXES):
        return "tar"
    if name.endswith(RAR_SUFFIXES):
        return "rar"
    if name.endswith(SEVEN_SUFFIXES):
        return "7z"
    if name.endswith(SINGLE_SUFFIXES):
        return "single"
    if zipfile.is_zipfile(path):
        return "zip"
    return ""


_SKIP_DIRS = {"libraries", "versions", "assets", "logs", "crash-reports",
              "saves", "resourcepacks", "shaderpacks", "screenshots", "backups"}


def _extract_zip(path: Path, destination: Path) -> None:
    try:
        with zipfile.ZipFile(path) as archive:
            for member in archive.infolist():
                name = member.filename
                if name.endswith("/"):
                    continue
                parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".", "..")]
                if not parts:
                    continue
                target = destination.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
    except zipfile.BadZipFile as exc:
        raise ArchiveError(f"{path.name} is not a readable zip file: {exc}") from exc


def _extract_tar(path: Path, destination: Path) -> None:
    try:
        with tarfile.open(path) as archive:
            for member in archive.getmembers():
                if not member.isfile():
                    continue
                parts = [p for p in member.name.replace("\\", "/").split("/")
                         if p not in ("", ".", "..")]
                if not parts:
                    continue
                target = destination.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    continue
                with source, open(target, "wb") as out:
                    shutil.copyfileobj(source, out)
    except tarfile.TarError as exc:
        raise ArchiveError(f"{path.name} is not a readable tar file: {exc}") from exc


def _run_tool(cmd: Sequence[str], timeout: float = EXTRACT_TIMEOUT) -> Tuple[bool, str]:
    try:
        done = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    return done.returncode == 0, (done.stdout or "").strip()


_EXTRACTORS = {
    "rar": [["unrar", "x", "-o+", "-y"], ["bsdtar", "-xf"]],
    "7z": [["7z", "x", "-y", "-o."], ["7zz", "x", "-y", "-o."],
           ["7za", "x", "-y", "-o."], ["bsdtar", "-xf"]],
}


def _extract_with_tool(path: Path, destination: Path, kind: str) -> None:
    errors: List[str] = []
    for base in _EXTRACTORS.get(kind, []):
        cmd = [base[0]] + base[1:]
        if base[0] == "bsdtar":
            cmd = [cmd[0], "-C", str(destination)] + cmd[1:] + [str(path)]
        else:
            cmd = cmd + [str(path)]
            if base[0].startswith("7z"):
                cmd = [base[0]] + base[1:-1] + [f"-o{destination}", str(path)]
        ok, output = _run_tool(cmd)
        if ok:
            return
        errors.append(f"{base[0]}: {output.splitlines()[-1] if output else 'failed'}")
    hint = "; ".join(errors) or "no extractor found"
    raise ArchiveError(f"{path.name} cannot be opened on this PC ({hint}). Unpack it "
                       f"yourself and drop the .jar files, or install 7-Zip.")


def extract_archive(path: Path, destination: Path) -> None:
    kind = archive_kind(path)
    if not kind:
        raise ArchiveError(f"{path.name} is not an archive")
    destination.mkdir(parents=True, exist_ok=True)
    if kind == "zip":
        _extract_zip(path, destination)
    elif kind == "tar":
        _extract_tar(path, destination)
    elif kind == "single":
        raise ArchiveError(f"{path.name} is a single compressed file, not a mod pack")
    else:
        _extract_with_tool(path, destination, kind)


def _walk_jars(root: Path, max_depth: int = 5) -> List[Path]:
    found: List[Path] = []
    base = len(root.parts)
    for path in sorted(root.rglob("*.jar")):
        if any(part in _SKIP_DIRS for part in path.relative_to(root).parts[:-1]):
            continue
        if len(path.parts) - base > max_depth:
            continue
        if path.name.endswith(DISABLED_SUFFIX + ".jar"):
            continue
        found.append(path)
    return found


def _pack_mods_dir(root: Path) -> Optional[Path]:
    """The ``mods/`` folder of a dropped folder or pack, when it has one."""
    direct = root / MODS_NAME
    if direct.is_dir():
        return direct
    for candidate in root.rglob(MODS_NAME):
        if candidate.is_dir() and not any(part in _SKIP_DIRS
                                          for part in candidate.relative_to(root).parts):
            return candidate
    return None


def is_shaderpack(path: Path) -> bool:
    """Does this zip or folder look like an Iris/OptiFine shader pack?

    A shader pack is not a mod and has no loader metadata; what it does have is
    a ``shaders/`` folder with ``shaders.properties`` and its GLSL sources.
    """
    if path.is_dir():
        for folder in [path] + sorted(p for p in path.rglob(SHADERS_MARKER) if p.is_dir()):
            inner = folder / SHADERS_MARKER if folder.name != SHADERS_MARKER else folder
            if inner.is_dir() and (inner / "shaders.properties").is_file():
                return True
            if inner.is_dir() and any(inner.glob("*.vsh")):
                return True
        return False
    if not path.name.lower().endswith(".zip"):
        return False
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
    except (zipfile.BadZipFile, OSError):
        return False
    return _shader_names(names)


def _shader_names(names: Iterable[str]) -> bool:
    for name in names:
        clean = str(name).lstrip("./")
        if clean.startswith(SHADERS_MARKER + "/") and clean.endswith(
                (".properties", ".vsh", ".fsh")):
            return True
    return False


def _download(url: str, destination: Path, hashes: Dict[str, str],
              logger: Optional[Callable[[str], None]] = None) -> Optional[str]:
    """Fetch one file of a modpack; ``None`` when it arrived and matched."""
    try:
        with urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT) as response:
            data = response.read()
    except Exception as exc:                       # offline, 404, TLS, ...
        return f"could not download it ({exc})"
    for kind, want in (hashes or {}).items():
        algorithm = {"sha1": "sha1", "sha512": "sha512", "sha256": "sha256"}.get(kind)
        if not algorithm:
            continue
        digest = hashlib.new(algorithm, data).hexdigest()
        if digest.lower() != str(want).lower():
            return f"the download did not match the pack's {kind}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    if logger:
        logger(f"Downloaded {destination.name} ({human_size(len(data))})")
    return None


def _mrpack_mods(path: Path, workdir: Path,
                 logger: Optional[Callable[[str], None]] = None) -> Tuple[List[Path], List[Tuple[str, str]]]:
    """The jars of a Modrinth pack: downloaded from its index, not inside it."""
    problems: List[Tuple[str, str]] = []
    jars: List[Path] = []
    try:
        with zipfile.ZipFile(path) as archive:
            index = _json_snippet(archive.read("modrinth.index.json"))
            overrides = [n for n in archive.namelist()
                         if n.startswith(("overrides/", "client-overrides/")) and n.endswith(".jar")]
            for name in overrides:
                parts = [p for p in name.split("/") if p not in ("", "..")]
                target = workdir.joinpath(*parts[1:]) if len(parts) > 1 else workdir / ""
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(name))
                if target.is_file():
                    jars.append(target)
    except zipfile.BadZipFile as exc:
        raise ArchiveError(f"{path.name} is not a readable modpack: {exc}") from exc
    except KeyError:
        raise ArchiveError(f"{path.name} is not a Modrinth pack (no modrinth.index.json)")

    files = index.get("files") if isinstance(index.get("files"), list) else []
    for entry in files:
        if not isinstance(entry, dict):
            continue
        relative = str(entry.get("path") or "")
        if not relative.lower().endswith(".jar") or "/mods/" not in f"/{relative}":
            continue
        downloads = entry.get("downloads") if isinstance(entry.get("downloads"), list) else []
        url = str(downloads[0]) if downloads else ""
        name = Path(relative).name
        if not url:
            problems.append((name, "the pack lists no download for it"))
            continue
        target = workdir / MODS_NAME / name
        failed = _download(url, target, entry.get("hashes") or {}, logger)
        if failed:
            problems.append((name, failed))
        else:
            jars.append(target)
    if not jars and problems:
        raise ArchiveError(f"{path.name}: none of its mods could be downloaded "
                           f"({problems[0][1]}).")
    return jars, problems


def collect_local_mods(paths: Sequence[Path],
                       logger: Optional[Callable[[str], None]] = None,
                       workdir: Optional[Path] = None) -> Tuple[List[LocalMod], List[Tuple[str, str]]]:
    """Turn anything dropped into the list of jars to copy.

    Returns ``(mods, skipped)`` where ``skipped`` holds ``(name, reason)`` pairs
    for the things that were not mods at all - one bad file never stops the rest.
    """
    mods: List[LocalMod] = []
    skipped: List[Tuple[str, str]] = []
    seen: set = set()
    temp = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="ps4m-mods-"))

    def _size_of(target: Path) -> int:
        try:
            return target.stat().st_size if target.is_file() else sum(
                p.stat().st_size for p in target.rglob("*") if p.is_file())
        except OSError:
            return 0
    owned = workdir is None
    try:
        for raw in paths:
            source = Path(raw)
            if not source.exists():
                skipped.append((source.name, "the file is gone"))
                continue
            jars: List[Path] = []
            if is_shaderpack(source):
                mods.append(LocalMod(source=source, size=_size_of(source),
                                     from_=source.name, kind="shader"))
                if logger:
                    logger(f"{source.name}: a shader pack")
                continue
            if source.is_dir():
                folder = _pack_mods_dir(source) or source
                jars = _walk_jars(folder)
                if not jars:
                    skipped.append((source.name, "no .jar file in that folder"))
            elif source.name.lower().endswith(".jar"):
                jars = [source]
            elif source.name.lower().endswith(".mrpack"):
                try:
                    jars, problems = _mrpack_mods(source, temp / source.stem, logger)
                    skipped.extend(problems)
                except ArchiveError as exc:
                    skipped.append((source.name, str(exc)))
                    continue
            elif archive_kind(source):
                destination = temp / source.stem
                try:
                    extract_archive(source, destination)
                except ArchiveError as exc:
                    skipped.append((source.name, str(exc)))
                    continue
                folder = _pack_mods_dir(destination) or destination
                jars = _walk_jars(folder)
                if not jars:
                    skipped.append((source.name, "no .jar file inside it"))
            else:
                skipped.append((source.name, "not a mod jar or an archive"))
                continue

            for jar in jars:
                if jar.name in seen:
                    continue
                seen.add(jar.name)
                try:
                    size = jar.stat().st_size
                except OSError:
                    size = 0
                mods.append(LocalMod(source=jar, size=size, meta=read_mod_meta(jar),
                                     from_=source.name))
                if logger:
                    logger(f"{jar.name}: {mods[-1].meta.label}")
        return mods, skipped
    finally:
        if owned:
            with contextlib.suppress(Exception):
                shutil.rmtree(temp, ignore_errors=True)


# --------------------------------------------------------------------------
# The console side: instances and their mods folder
# --------------------------------------------------------------------------

@dataclass
class Instance:
    """One launcher instance on the console."""

    id: str
    path: str                        # /data/orbis-jdk/launcher/instances/<id>
    game: str = ""                   # .../<id>/game (or the instance itself)
    mods: str = ""                   # .../<id>/game/mods
    shaderpacks: str = ""            # .../<id>/game/shaderpacks
    name: str = ""
    mc_version: str = ""
    loader: str = UNKNOWN
    note: str = ""

    @property
    def label(self) -> str:
        bits = [self.name or self.id]
        if self.mc_version:
            bits.append(f"MC {self.mc_version}")
        if self.loader and self.loader != UNKNOWN:
            bits.append(loader_label(self.loader))
        return " · ".join(bits)


def _join(*parts: str) -> str:
    clean = [str(p).strip("/") for p in parts if str(p or "").strip("/")]
    return "/" + "/".join(clean)


def _instance_meta(ftp, instance_dir: str) -> Dict[str, str]:
    """Read what the launcher recorded about an instance, tolerantly."""
    info: Dict[str, str] = {}
    for name in INSTANCE_META_FILES:
        remote = _join(instance_dir, name)
        try:
            text = ftp.read_text(remote)
        except Exception:
            continue
        if name.endswith(".json"):
            raw = _json_snippet(text.encode("utf-8", "replace"))
            if not raw:
                continue
            for key in ("name", "displayName", "instanceName"):
                if isinstance(raw.get(key), str) and raw[key]:
                    info.setdefault("name", raw[key])
            for key in ("minecraftVersion", "mcVersion", "gameVersion", "version"):
                value = raw.get(key)
                if isinstance(value, str) and parse_version(value):
                    info.setdefault("mc_version", value)
                elif isinstance(value, dict):
                    value = value.get("minecraft") or value.get("mc")
                    if isinstance(value, str) and parse_version(value):
                        info.setdefault("mc_version", value)
            for key in ("loader", "modLoader", "type", "kind"):
                value = raw.get(key)
                if isinstance(value, str) and value.lower() in (
                        FABRIC, QUILT, FORGE, NEOFORGE, VANILLA):
                    info.setdefault("loader", value.lower())
            components = raw.get("components")
            if isinstance(components, list):
                for component in components:
                    if not isinstance(component, dict):
                        continue
                    uid = str(component.get("uid") or "")
                    version = str(component.get("version") or "")
                    if uid == "net.minecraft" and parse_version(version):
                        info.setdefault("mc_version", version)
                    for loader in (FABRIC, QUILT, FORGE, NEOFORGE):
                        if loader in uid:
                            info.setdefault("loader", loader)
        else:
            text = str(text or "")
            match = re.search(r"(?:^|\n)\s*(?:name|instance)\s*=\s*(.+)", text)
            if match:
                info.setdefault("name", match.group(1).strip())
            match = re.search(r"(?:^|\n)\s*(?:version|mcVersion)\s*=\s*[\"']?([\d.]+)", text)
            if match:
                info.setdefault("mc_version", match.group(1))
            for loader in (NEOFORGE, FABRIC, QUILT, FORGE, VANILLA):
                if loader in text.lower():
                    info.setdefault("loader", loader)
                    break
    return info


def _guess_loader(ftp, game_dir: str) -> str:
    """Fallback: look for a loader's own libraries in the instance."""
    for probe, loader in ((("libraries/net/fabricmc",), FABRIC),
                          (("libraries/net/neoforged",), NEOFORGE),
                          (("libraries/net/minecraftforge",), FORGE),
                          (("libraries/org/quiltmc",), QUILT)):
        for relative in probe:
            try:
                exists, _is_dir = ftp.exists(_join(game_dir, relative))
            except Exception:
                exists = False
            if exists:
                return loader
    return UNKNOWN


def find_instances(ftp, root: str = INSTANCE_ROOT,
                   logger: Optional[Callable[[str], None]] = None) -> List[Instance]:
    """Every instance under ``root``, with the folder its mods belong in."""
    root = (root or INSTANCE_ROOT).rstrip("/") or "/"
    exists, is_dir = ftp.exists(root)
    if not exists:
        raise ModError(f"There is no {root} on the console. Start the Roberix launcher once, "
                       f"then create an instance in it - that is what makes the folder.")
    if not is_dir:
        raise ModError(f"{root} is a file, not the launcher's instance folder.")
    found: List[Instance] = []
    for entry in sorted(ftp.listdir(root), key=lambda e: getattr(e, "name", "")):
        if not getattr(entry, "is_dir", False) or getattr(entry, "name", "").startswith("."):
            continue
        instance_dir = getattr(entry, "path", "") or _join(root, entry.name)
        game_ok, game_dir = ftp.exists(_join(instance_dir, GAME_DIR))
        game = _join(instance_dir, GAME_DIR) if game_ok and game_dir else instance_dir
        info = _instance_meta(ftp, instance_dir)
        loader = info.get("loader") or _guess_loader(ftp, game)
        instance = Instance(id=entry.name, path=instance_dir, game=game,
                            mods=_join(game, MODS_NAME),
                            shaderpacks=_join(game, SHADER_NAME),
                            name=info.get("name", ""),
                            mc_version=info.get("mc_version", ""),
                            loader=loader)
        found.append(instance)
        if logger:
            logger(f"Instance {instance.id}: {instance.label} -> {instance.mods}")
    return found


def list_mods(ftp, mods_dir: str,
              logger: Optional[Callable[[str], None]] = None) -> List[RemoteMod]:
    """The jars in one mods folder, disabled ones included."""
    try:
        entries = ftp.listdir(mods_dir)
    except Exception as exc:
        if logger:
            logger(f"No mods folder at {mods_dir} yet ({exc})")
        return []
    mods: List[RemoteMod] = []
    for entry in entries:
        name = getattr(entry, "name", "")
        lower = name.lower()
        if getattr(entry, "is_dir", False):
            continue
        if not (lower.endswith(".jar") or lower.endswith(".jar" + DISABLED_SUFFIX)):
            continue
        enabled = not name.lower().endswith(DISABLED_SUFFIX)
        mods.append(RemoteMod(path=getattr(entry, "path", "") or _join(mods_dir, name),
                              file=name, enabled=enabled,
                              size=getattr(entry, "size", 0) or 0,
                              mtime=getattr(entry, "mtime", None)))
    mods.sort(key=lambda m: m.enabled_file.lower())
    return mods


def instance_problems(instance: Instance, mod: LocalMod) -> List[str]:
    """Why ``mod`` may not work on ``instance`` - warnings, never a refusal."""
    problems: List[str] = []
    meta = mod.meta
    if meta.error:
        return [f"{mod.name}: its metadata could not be read ({meta.error})"]
    if instance.loader == VANILLA:
        problems.append("the instance is Vanilla: install Fabric, Quilt, Forge or NeoForge "
                        "in the Roberix launcher, then copy the mod again")
        return problems
    if meta.loader != UNKNOWN and not loader_accepts(instance.loader, meta.loader):
        problems.append(f"built for {loader_label(meta.loader)}, but the instance runs "
                        f"{loader_label(instance.loader)}")
    if meta.mc_range and instance.mc_version and not range_allows(meta.mc_range,
                                                                  instance.mc_version):
        problems.append(f"wants Minecraft {meta.mc_range}, the instance is "
                        f"{instance.mc_version}")
    if meta.loader == UNKNOWN and not meta.mod_id:
        problems.append("no loader metadata inside it - it may be a library or a "
                        "resource pack rather than a mod")
    return problems


def install_mods(ftp, instance: Instance, mods: Sequence[LocalMod],
                 logger: Optional[Callable[[str], None]] = None,
                 progress: Optional[Callable[[int, int], None]] = None,
                 replace: bool = True) -> InstallReport:
    """Copy every jar into the instance's ``mods/`` folder.

    A file of the same name that is already there is replaced (that is what
    updating a mod looks like), including a disabled copy of it.
    """
    report = InstallReport(target=instance.mods)
    if not instance.mods:
        raise ModError("No instance was picked, so there is no mods folder to copy into.")
    if not mods:
        return report
    ftp.ensure_dir(instance.mods)
    existing: Dict[str, RemoteMod] = {}
    for remote in list_mods(ftp, instance.mods):
        existing[remote.enabled_file.lower()] = remote
    total = sum(max(1, mod.size) for mod in mods)
    sent = 0
    for mod in mods:
        try:
            previous = existing.get(mod.name.lower())
            if previous is not None and replace:
                try:
                    ftp.delete(previous.path)
                except Exception as exc:
                    report.failed.append((mod.name, f"the old copy could not be removed ({exc})"))
                    continue
                report.replaced.append(previous.file)
            if mod.is_shader:
                target = _join(instance.shaderpacks or _join(instance.game, SHADER_NAME),
                               mod.name)
                _send_shader(ftp, mod.source, target, logger)
                sent += max(1, mod.size)
                if progress:
                    progress(sent, total)
                report.installed.append(mod.name)
                report.shaders.append(mod.name)
                if logger:
                    logger(f"Copied the shader pack {mod.name} to {target}")
                continue
            for warning in instance_problems(instance, mod):
                report.warnings.append((mod.name, warning))
            base = sent

            def note(done: int, _file_total: int, base: int = base) -> None:
                if progress:
                    progress(base + done, total)

            ftp.upload(mod.source, _join(instance.mods, mod.name), progress=note)
            sent += max(1, mod.size)
            if progress:
                progress(sent, total)
            report.installed.append(mod.name)
            if logger:
                logger(f"Copied {mod.name} ({mod.size} bytes) to {instance.mods}")
        except Exception as exc:
            report.failed.append((mod.name, str(exc)))
            if logger:
                logger(f"{mod.name}: {exc}")
    return report


def _send_shader(ftp, source: Path, target: str,
                 logger: Optional[Callable[[str], None]] = None) -> None:
    """Upload a shader pack, whether it was dropped as a zip or a folder."""
    if source.is_file():
        folder = target[:target.rfind("/")] or "/"
        ftp.ensure_dir(folder)
        ftp.upload(source, target)
        return
    ftp.ensure_dir(target)
    base = len(source.parts)
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        relative = "/".join(path.parts[base - 1:])
        remote = _join(target, relative)
        parent = remote[:remote.rfind("/")]
        if parent and parent != target:
            ftp.ensure_dir(parent)
        ftp.upload(path, remote)
        if logger:
            logger(f"  {relative}")


def set_enabled(ftp, mod: RemoteMod, enabled: bool) -> str:
    """Enable/disable a mod by renaming it, the way every launcher does.

    Returns the path it ended up at.
    """
    name = Path(mod.path).name
    base = name[:-len(DISABLED_SUFFIX)] if name.endswith(DISABLED_SUFFIX) else name
    target_name = base if enabled else base + DISABLED_SUFFIX
    folder = mod.path[:mod.path.rfind("/")] or "/"
    target = _join(folder, target_name)
    if target == mod.path:
        return mod.path
    exists, _is_dir = ftp.exists(target)
    if exists:
        raise ModError(f"{target_name} is already in the mods folder.")
    ftp.rename(mod.path, target)
    return target


def remove_mods(ftp, mods: Sequence[RemoteMod],
                logger: Optional[Callable[[str], None]] = None) -> int:
    removed = 0
    for mod in mods:
        ftp.delete(mod.path)
        removed += 1
        if logger:
            logger(f"Removed {mod.path}")
    return removed


def download_mods(ftp, mods: Sequence[RemoteMod], destination: Path,
                  progress: Optional[Callable[[int, int], None]] = None) -> List[Path]:
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    saved: List[Path] = []
    for mod in mods:
        target = destination / Path(mod.path).name
        ftp.download(mod.path, target, progress=progress)
        saved.append(target)
    return saved


def is_mods_folder(path: str) -> bool:
    """Does this remote path look like an instance's ``mods`` folder?"""
    return str(path or "").rstrip("/").rsplit("/", 1)[-1] == MODS_NAME
