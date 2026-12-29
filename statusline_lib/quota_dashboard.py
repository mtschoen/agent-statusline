"""Quota dashboard transport and the schoen_fleet service-status v1 contract."""

from __future__ import annotations

import contextlib
import http.client
import ipaddress
import json
import math
import os
import shlex
import sys
import tempfile
import time
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

_SERVICE = "inference-manager"
_STATUS_FILENAME = "service-status.json"
_DEFAULT_PORT = 8001
_DEFAULT_BIND_HOST = "127.0.0.1"
_ENCODING = "utf-8"
_PROVIDERS_PATH = "/api/quota/providers"
_OBSERVED_PATH = "/api/quota/observed"
_MAX_BODY_BYTES = 512 * 1024


@dataclass(frozen=True)
class ServiceState:
    state: str = "unknown"
    since: float | None = None
    checked_at: float | None = None
    reason: str = ""
    source: str = ""


@dataclass(frozen=True)
class DashboardOutcome:
    kind: str
    payload: dict | None = None
    reason: str = ""


def service_status_path():
    """Use the same directory as schoen_fleet's host registry."""
    registry = os.environ.get("SCHOEN_FLEET_REGISTRY_PATH", "").strip()
    directory = (
        os.path.dirname(registry)
        if registry
        else os.path.join(os.path.expanduser("~"), ".schoen_fleet")
    )
    return os.path.join(directory, _STATUS_FILENAME)


def _load_services(path):
    try:
        with open(path, encoding=_ENCODING) as report:
            data = json.load(report)
    except (OSError, ValueError, RecursionError):
        return {}
    if (
        isinstance(data, dict)
        and type(data.get("version")) is int
        and data["version"] == 1
        and isinstance(data.get("services"), dict)
    ):
        return data["services"]
    return {}


def _finite_number(value):
    with contextlib.suppress(OverflowError):
        return type(value) in (float, int) and math.isfinite(value)
    return False


def _parse_state(entry):
    if (
        isinstance(entry, dict)
        and entry.get("state") in ("online", "offline")
        and entry.get("source") in ("caller", "probe")
        and isinstance(entry.get("reason"), str)
        and _finite_number(entry.get("since"))
        and _finite_number(entry.get("checked_at"))
    ):
        return ServiceState(
            state=entry["state"],
            since=entry["since"],
            checked_at=entry["checked_at"],
            reason=entry["reason"],
            source=entry["source"],
        )
    return ServiceState()


def read_service_state(service=_SERVICE, *, path=None, now=None):
    state = _parse_state(_load_services(path or service_status_path()).get(service))
    if state.checked_at is not None:
        age = (time.time() if now is None else now) - state.checked_at
        if 0 <= age <= (120.0 if state.source == "caller" else 600.0):
            return state
    return ServiceState()


def _lock_status_file(descriptor):
    # Same inode on POSIX and same byte range on Windows as schoen_fleet's FileLock.
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(descriptor, msvcrt.LK_LOCK, 1)
    else:
        import fcntl

        fcntl.flock(descriptor, fcntl.LOCK_EX)


def _save_services(path, services):
    parent = os.path.dirname(path) or "."
    with tempfile.TemporaryDirectory(dir=parent) as directory:
        temporary = os.path.join(directory, _STATUS_FILENAME)
        with open(temporary, "w", encoding=_ENCODING) as report:
            json.dump({"version": 1, "services": services}, report)
            report.flush()
            os.fsync(report.fileno())
        os.replace(temporary, path)

    if os.name != "nt":
        descriptor = os.open(parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def report_service_unreachable(
    service=_SERVICE, reason="unreachable", *, path=None, now=None
):
    """Record a caller-observed connect failure, best-effort on local I/O errors."""
    path = path or service_status_path()
    now = time.time() if now is None else now
    state = ServiceState("offline", now, now, reason.strip() or "unreachable", "caller")
    with contextlib.suppress(OSError):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(f"{path}.lock", "a+b") as lock:
            lock.seek(0)
            _lock_status_file(lock.fileno())
            services = _load_services(path)
            previous = _parse_state(services.get(service))
            if (
                previous.state == "offline"
                and previous.since is not None
                and previous.since <= now
            ):
                state = replace(state, since=previous.since)
            services[service] = vars(state)
            _save_services(path, services)
    return state


def _onboard_path():
    home = os.path.expanduser("~")
    if os.name == "nt":
        root = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        root = os.path.join(root, "schoen-lab")
    elif sys.platform == "darwin":
        root = os.path.join(home, "Library", "Application Support")
    else:
        root = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    return os.path.join(root, "schoen-lab", "onboard.toml")


def _dashboard_choices():
    """Read the two generated, single-line scalar choices from onboard.toml."""
    choices = {}
    with (
        contextlib.suppress(OSError, UnicodeError),
        open(_onboard_path(), encoding=_ENCODING) as config,
    ):
        in_choices = False
        for line in config:
            stripped = line.strip()
            if stripped.startswith("["):
                in_choices = stripped.partition("#")[0].strip() == "[choices]"
            key, _, value = stripped.partition("=")
            key = key.strip()
            name = key.removeprefix("inference_manager_dashboard_")
            if in_choices and name in ("bind_host", "port") and name != key:
                with contextlib.suppress(ValueError):
                    (scalar,) = shlex.split(value, comments=True)
                    choices[name] = scalar
    return choices


def local_dashboard_url():
    """Resolve the host's dashboard bind address to a client URL."""
    choices = _dashboard_choices()
    raw_port = choices.get("port", "")
    port = _DEFAULT_PORT
    if (
        raw_port.isascii()
        and raw_port.isdecimal()
        and len(raw_port) <= 5
        and 1 <= int(raw_port) <= 65535
    ):
        port = int(raw_port)
    host = _DEFAULT_BIND_HOST
    with contextlib.suppress(ValueError):
        address = ipaddress.ip_address(choices.get("bind_host", ""))
        if address.version == 6:
            host = "[::1]" if address.is_unspecified else f"[{address}]"
        elif not address.is_unspecified:
            host = str(address)
    return f"http://{host}:{port}"


def dashboard_url(host, path=_PROVIDERS_PATH):
    """Build an HTTP(S) endpoint from a bare host[:port] or a dashboard URL."""
    authority = (host or "").strip()
    if any(character.isspace() or ord(character) < 32 for character in authority):
        return None
    if "://" not in authority:
        bare_host = authority.split("/", 1)[0]
        if bare_host.count(":") > 1 and not bare_host.startswith("["):
            authority = f"[{bare_host}]"
        authority = f"http://{authority}"
    try:
        parsed = urlsplit(authority)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None
        port = parsed.port
    except ValueError:
        return None
    netloc = f"{parsed.netloc}:{_DEFAULT_PORT}" if port is None else parsed.netloc
    return f"{parsed.scheme}://{netloc}{path}"


def is_loopback_host(host):
    url = dashboard_url(host)
    if url is None:
        return False
    hostname = urlsplit(url).hostname or ""
    if hostname.rstrip(".") == "localhost":
        return True
    with contextlib.suppress(ValueError):
        return ipaddress.ip_address(hostname).is_loopback
    return False


def request_dashboard(
    url, method, *, body=None, hop="", read_timeout=10.0, timeout=2.0
):
    """Distinguish a failed connection from failures after it was established."""
    target = urlsplit(url)
    connection_type = (
        http.client.HTTPSConnection
        if target.scheme == "https"
        else http.client.HTTPConnection
    )
    connection = connection_type(target.hostname, target.port, timeout=timeout)
    try:
        try:
            connection.connect()
        except OSError as error:
            return DashboardOutcome(
                "connect_error", reason=f"{type(error).__name__}: {error}"
            )
        connection.sock.settimeout(read_timeout)
        headers = {"Accept": "application/json", "User-Agent": "agent-statusline/1.0"}
        if hop:
            headers["X-Quota-Proxy-Hop"] = hop
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, target.path, body=body, headers=headers)
        with contextlib.closing(connection.getresponse()) as response:
            if method == "POST" and response.status in (404, 405):
                return DashboardOutcome("not_supported")
            if response.status == 200:
                raw = response.read(_MAX_BODY_BYTES + 1)
                if len(raw) <= _MAX_BODY_BYTES:
                    payload = json.loads(raw.decode(_ENCODING))
                    if isinstance(payload, dict):
                        return DashboardOutcome("ok", payload=payload)
    except (http.client.HTTPException, OSError, ValueError, RecursionError):
        return DashboardOutcome("request_error")
    finally:
        connection.close()
    return DashboardOutcome("request_error")


def _post_quota_observed(url, rate_limits, *, hop, read_timeout):
    body = json.dumps({"rate_limits": rate_limits} if rate_limits else {}).encode(
        _ENCODING
    )
    return request_dashboard(url, "POST", body=body, hop=hop, read_timeout=read_timeout)


def _fetch_quota_payload(url, *, hop, read_timeout):
    return request_dashboard(url, "GET", hop=hop, read_timeout=read_timeout)


def fetch_observed_or_providers(host, rate_limits, *, hop, read_timeout):
    observed = dashboard_url(host, _OBSERVED_PATH)
    if observed is None:
        return DashboardOutcome("request_error")
    result = _post_quota_observed(
        observed, rate_limits, hop=hop, read_timeout=read_timeout
    )
    if result.kind == "not_supported":
        return _fetch_quota_payload(
            dashboard_url(host), hop=hop, read_timeout=read_timeout
        )
    return result
