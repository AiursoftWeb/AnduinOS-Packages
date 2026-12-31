"""Flathub mirror validation, speed probing, and system remote inspection for App Center."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import configparser
from dataclasses import dataclass
import gzip
import hashlib
import io
import os
import platform
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

from gi.repository import GLib


FLATHUB_REMOTE = "flathub"
FLATHUB_OFFICIAL_REPO = "https://dl.flathub.org/repo/flathub.flatpakrepo"
FLATHUB_HELPER = "/usr/libexec/anduinos-app-center/flathub-source-helper"
FLATHUB_SOURCES: dict[str, str] = {
    "official": "https://dl.flathub.org/repo",
    "sjtu": "https://mirror.sjtu.edu.cn/flathub",
    "ustc": "https://mirrors.ustc.edu.cn/flathub",
}

_MAX_REDIRECTS = 5
_SAFE_CHILD_ENV_KEYS = frozenset(
    {
        "LANG",
        "http_proxy",
        "https_proxy",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "no_proxy",
        "NO_PROXY",
    }
)


@dataclass(frozen=True)
class MirrorMeasurement:
    uri: str
    latency_ms: float
    bandwidth_mbps: float


def system_architecture(machine: str | None = None) -> str:
    value = (machine or platform.machine()).casefold()
    if value in {"x86_64", "amd64"}:
        return "amd64"
    if value in {"aarch64", "arm64"}:
        return "arm64"
    raise RuntimeError(f"Unsupported architecture: {value or 'unknown'}")


def safe_subprocess_env() -> dict[str, str]:
    """Build a minimal sanitized environment for invoking system flatpak binaries."""
    env = {k: v for k, v in os.environ.items() if k in _SAFE_CHILD_ENV_KEYS}
    env["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    env["LC_ALL"] = "C"
    return env


def validate_flathub_uri(uri: str) -> str:
    """Accept a single HTTP(S) Flathub repository base URL without URL or CLI tricks."""
    uri = uri.strip(" \t")
    if (
        not uri
        or len(uri) > 2048
        or uri.startswith("-")
        or any(ord(char) < 33 or ord(char) >= 127 for char in uri)
    ):
        raise ValueError("Enter one HTTP or HTTPS mirror address")
    if any(char in uri for char in "\\%?#"):
        raise ValueError("Mirror address contains an unsupported character")
    try:
        parsed = urllib.parse.urlsplit(uri)
        port = parsed.port
    except ValueError as error:
        raise ValueError("Mirror address has an invalid port") from error
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.netloc.endswith(":")
        or (port is not None and port == 0)
        or any(part in {".", ".."} for part in parsed.path.split("/"))
    ):
        raise ValueError("Enter an HTTP or HTTPS Flathub mirror address")
    return uri.rstrip("/")


def _validate_redirect_url(original_url: str, target_url: str) -> str:
    """Allow only safe HTTP(S) redirects and block HTTPS->HTTP downgrades."""
    if not target_url or any(ord(char) < 33 or ord(char) == 127 for char in target_url):
        raise ValueError("Invalid redirect address")
    try:
        orig = urllib.parse.urlsplit(original_url)
        parsed = urllib.parse.urlsplit(target_url)
        port = parsed.port
    except ValueError as error:
        raise ValueError("Redirect address has an invalid port") from error
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.netloc.endswith(":")
        or (port is not None and port == 0)
        or any(part in {".", ".."} for part in parsed.path.split("/"))
    ):
        raise ValueError("Unsafe redirect target")
    if orig.scheme == "https" and parsed.scheme != "https":
        raise ValueError("Refusing HTTPS-to-HTTP redirect downgrade")
    return target_url


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = _MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        _validate_redirect_url(req.full_url, resolved)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


_HARDENED_OPENER = urllib.request.build_opener(_SafeRedirectHandler())


def _default_urlopen(request: urllib.request.Request, timeout: float = 8):
    return _HARDENED_OPENER.open(request, timeout=timeout)


def current_flathub(runner: Callable[..., subprocess.CompletedProcess[str]] | None = None) -> str:
    """Read only the default system installation, including disabled remotes."""
    cmd = [
        "/usr/bin/flatpak",
        "remotes",
        "--system",
        "--show-disabled",
        "--columns=name,url",
    ]
    if runner is None:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=10,
            env=safe_subprocess_env(),
            check=False,
        )
    else:
        result = runner(
            cmd,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Could not read system Flathub")
    for line in result.stdout.splitlines():
        fields = line.split("\t")
        if fields[0] == FLATHUB_REMOTE:
            return fields[1].strip() if len(fields) > 1 else ""
    return ""


def _flathub_bytes(
    uri: str,
    path: str,
    *,
    opener: Callable[..., object],
    limit: int = 1024 * 1024,
    checksum: str | None = None,
) -> bytes:
    request = urllib.request.Request(
        f"{uri}/{path}",
        headers={"User-Agent": "AnduinOS-AppCenter/1.0"},
    )
    response = opener(request, timeout=8)
    try:
        if getattr(response, "status", 200) != 200:
            raise RuntimeError("Flathub metadata is unavailable")
        data = response.read(limit + 1)
    finally:
        response.close()
    if not data or len(data) > limit:
        raise RuntimeError("Flathub metadata has an invalid size")
    if checksum and hashlib.sha256(data).hexdigest() != checksum:
        raise RuntimeError("Flathub metadata checksum does not match")
    return data


def _flathub_variant(data: bytes, signature: str):
    try:
        variant = GLib.Variant.new_from_bytes(
            GLib.VariantType.new(signature),
            GLib.Bytes.new(data),
            False,
        )
    except GLib.Error as error:
        raise ValueError("Invalid Flathub metadata") from error
    if not variant.is_normal_form():
        raise ValueError("Invalid Flathub metadata")
    return variant.unpack()


def probe_flathub(
    uri: str,
    architecture: str | None = None,
    opener: Callable[..., object] | None = None,
) -> str:
    """Validate an actual Flathub repository and its current-architecture index."""
    uri = validate_flathub_uri(uri)
    open_fn = opener or _default_urlopen
    architecture = architecture or system_architecture()
    if architecture not in {"amd64", "arm64"}:
        raise ValueError("Unsupported Flatpak architecture")
    arch = {"amd64": "x86_64", "arm64": "aarch64"}[architecture]
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(
        _flathub_bytes(uri, "config", opener=open_fn, limit=65536).decode("utf-8")
    )
    if config.get("core", "collection-id", fallback="") != "org.flathub.Stable":
        raise ValueError("This address is not a Flathub mirror")
    index, _metadata = _flathub_variant(
        _flathub_bytes(uri, "summary.idx", opener=open_fn),
        "(a{s(ayaaya{sv})}a{sv})",
    )
    if arch not in index or len(index[arch][0]) != 32:
        raise ValueError("Flathub mirror lacks the current architecture")
    return bytes(index[arch][0]).hex()


def _flathub_sample(
    uri: str,
    summary_checksum: str,
    architecture: str,
    opener: Callable[..., object],
) -> str:
    """Resolve current AppStream data rather than pinning a static object hash."""
    compressed = _flathub_bytes(
        uri,
        f"summaries/{summary_checksum}.gz",
        opener=opener,
        limit=8 * 1024 * 1024,
    )
    limit = 16 * 1024 * 1024
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit or hashlib.sha256(data).hexdigest() != summary_checksum:
        raise ValueError("Invalid Flathub summary checksum or size")
    refs, _metadata = _flathub_variant(data, "(a(s(taya{sv}))a{sv})")
    arch = {"amd64": "x86_64", "arm64": "aarch64"}[architecture]
    checksum = next(
        (bytes(value[1]).hex() for ref, value in refs if ref == f"appstream2/{arch}"),
        None,
    )
    if not checksum or len(checksum) != 64:
        raise ValueError("Flathub AppStream reference is missing")

    def object_data(obj_checksum: str, kind: str, signature: str):
        obj = _flathub_bytes(
            uri,
            f"objects/{obj_checksum[:2]}/{obj_checksum[2:]}.{kind}",
            opener=opener,
            checksum=obj_checksum,
        )
        return _flathub_variant(obj, signature)

    commit = object_data(checksum, "commit", "(a{sv}aya(say)sstayay)")
    tree_checksum = bytes(commit[6]).hex()
    if len(tree_checksum) != 64:
        raise ValueError("Invalid Flathub root tree")
    files, _directories = object_data(tree_checksum, "dirtree", "(a(say)a(sayay))")
    file_checksum = next(
        (
            bytes(value).hex()
            for name, value in files
            if name in {"appstream.xml", "appstream.xml.gz"}
        ),
        None,
    )
    if not file_checksum or len(file_checksum) != 64:
        raise ValueError("Flathub AppStream data is missing")
    return f"objects/{file_checksum[:2]}/{file_checksum[2:]}.filez"


def measure_flathub_mirrors(
    architecture: str,
    *,
    candidates: tuple[str, ...] | None = None,
    opener: Callable[..., object] | None = None,
    clock: Callable[[], float] = time.monotonic,
    progress: Callable[[str, str, float], None] | None = None,
) -> tuple[MirrorMeasurement, ...]:
    """Measure reachable Flathub mirrors against one dynamically resolved object.

    Metadata selects a download sample only; Flatpak still verifies official
    signatures when installing. No remote configuration or trusted keys change.
    """
    open_fn = opener or _default_urlopen
    resolved_candidates = tuple(
        dict.fromkeys(
            validate_flathub_uri(uri)
            for uri in (FLATHUB_SOURCES.values() if candidates is None else candidates)
        )
    )

    def latency(uri: str) -> tuple[str, float, str] | None:
        started = clock()
        try:
            checksum = probe_flathub(uri, architecture, open_fn)
            elapsed = (clock() - started) * 1000
            if progress:
                progress("latency", uri, elapsed)
            return uri, elapsed, checksum
        except (OSError, ValueError, RuntimeError, GLib.Error, configparser.Error):
            return None

    with ThreadPoolExecutor(max_workers=3) as executor:
        reachable = [item for item in executor.map(latency, resolved_candidates) if item]
    reachable.sort(key=lambda item: item[1])

    sample: str | None = None
    for uri, _elapsed, checksum in reachable:
        try:
            sample = _flathub_sample(uri, checksum, architecture, open_fn)
            break
        except (OSError, EOFError, ValueError, RuntimeError, GLib.Error, zlib.error):
            continue
    if sample is None:
        raise RuntimeError("No usable Flathub download sample is reachable")

    def bandwidth(item: tuple[str, float, str]) -> MirrorMeasurement | None:
        uri, elapsed, _checksum = item
        started = clock()
        response = None
        try:
            request = urllib.request.Request(
                f"{uri}/{sample}",
                headers={"User-Agent": "AnduinOS-AppCenter/1.0"},
            )
            response = open_fn(request, timeout=5)
            if getattr(response, "status", 200) != 200:
                return None
            headers = getattr(response, "headers", {})
            if "text/html" in headers.get("Content-Type", ""):
                return None
            size = 0
            while clock() - started < 3.0 and size < 32 * 1024 * 1024:
                chunk = response.read(65536)
                if not chunk:
                    break
                size += len(chunk)
            duration = clock() - started
            if not size or duration <= 0:
                return None
            speed = size * 8 / duration / 1024 / 1024
            if progress:
                progress("bandwidth", uri, speed)
            return MirrorMeasurement(uri, elapsed, speed)
        except (OSError, ValueError):
            return None
        finally:
            if response is not None:
                response.close()

    with ThreadPoolExecutor(max_workers=3) as executor:
        measured = [item for item in executor.map(bandwidth, reachable) if item]
    if not measured:
        raise RuntimeError("No Flathub mirror could download the sample")
    return tuple(sorted(measured, key=lambda item: (-item.bandwidth_mbps, item.latency_ms)))
