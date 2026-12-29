"""Verify the quota dashboard's availability and transport contracts offline."""

from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from statusline_lib import quota_dashboard as dashboard

_ENCODING = "utf-8"
_CHECKED_AT = 1000
_PRIMARY_READ_TIMEOUT = 10
_PRIMARY_HOP = "1"


class ServiceStatusTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "fleet" / "service-status.json"

    def test_status_path(self):
        with patch.dict(os.environ, {"SCHOEN_FLEET_REGISTRY_PATH": ""}):
            self.assertEqual(
                dashboard.service_status_path(),
                os.path.join(
                    os.path.expanduser("~"), ".schoen_fleet", "service-status.json"
                ),
            )
        with patch.dict(
            os.environ,
            {"SCHOEN_FLEET_REGISTRY_PATH": str(self.path.with_name("hosts.json"))},
        ):
            self.assertEqual(dashboard.service_status_path(), str(self.path))

    def test_freshness_and_validation(self):
        self.path.parent.mkdir()
        entry = {
            "state": "offline",
            "source": "caller",
            "checked_at": _CHECKED_AT,
            "since": 950,
            "reason": "connection refused",
        }
        cases = (
            (entry, 1120, "offline"),
            (entry, 1121, "unknown"),
            (entry, 999, "unknown"),
            ({**entry, "source": "probe", "state": "online"}, 1600, "online"),
            ({**entry, "source": "probe"}, 1601, "unknown"),
            ({**entry, "since": float("inf")}, 1000, "unknown"),
            ({**entry, "checked_at": True}, 1000, "unknown"),
            ({**entry, "checked_at": 10**400}, 1000, "unknown"),
            ({**entry, "reason": None}, 1000, "unknown"),
            ({**entry, "source": "other"}, 1000, "unknown"),
            ({**entry, "state": "other"}, 1000, "unknown"),
            ([], 1000, "unknown"),
        )
        self.assertEqual(dashboard.read_service_state(path=self.path).state, "unknown")
        for report, now, expected in cases:
            with self.subTest(report=report, now=now):
                self.path.write_text(
                    json.dumps(
                        {"version": 1, "services": {"inference-manager": report}}
                    ),
                    encoding=_ENCODING,
                )
                self.assertEqual(
                    dashboard.read_service_state(path=self.path, now=now).state,
                    expected,
                )
        for invalid in (
            b"\xff",
            b"{",
            b"[]",
            b'{"version": true, "services": {}}',
            b'{"version": 2, "services": {}}',
            b'{"version": 1, "services": []}',
        ):
            self.path.write_bytes(invalid)
            self.assertEqual(
                dashboard.read_service_state(path=self.path).state, "unknown"
            )

    def test_writer_preserves_services_and_since(self):
        with patch.object(dashboard.time, "time", return_value=_CHECKED_AT):
            other = dashboard.report_service_unreachable("gitea", path=self.path)
        first = dashboard.report_service_unreachable(path=self.path, now=1050)
        again = dashboard.report_service_unreachable(
            reason=" DNS ", path=self.path, now=1175
        )
        self.assertEqual(first.since, 1050)
        self.assertEqual(again.since, 1050)
        self.assertEqual(dashboard.read_service_state(path=self.path, now=1175), again)
        self.assertEqual(
            dashboard.read_service_state("gitea", path=self.path, now=_CHECKED_AT),
            other,
        )
        services = json.loads(self.path.read_text(encoding=_ENCODING))["services"]
        self.assertEqual(
            services["inference-manager"],
            {
                "state": "offline",
                "source": "caller",
                "reason": "DNS",
                "checked_at": 1175,
                "since": 1050,
            },
        )
        repaired = dashboard.report_service_unreachable(
            reason=" ", path=self.path, now=1025
        )
        self.assertEqual(repaired.since, 1025)
        self.assertEqual(repaired.reason, "unreachable")

    def test_writer_is_best_effort_and_cleans_up(self):
        first = dashboard.report_service_unreachable(path=self.path, now=_CHECKED_AT)
        with patch.object(dashboard.os, "replace", side_effect=PermissionError):
            self.assertEqual(
                dashboard.report_service_unreachable(path=self.path, now=1010).since,
                1000,
            )
        self.assertEqual(
            dashboard.read_service_state(path=self.path, now=_CHECKED_AT), first
        )
        self.assertEqual(
            {path.name for path in self.path.parent.iterdir()},
            {"service-status.json", "service-status.json.lock"},
        )

    def test_foreign_lock_uses_the_same_sidecar(self):
        foreign = "fcntl" if os.name == "nt" else "msvcrt"
        fake = Mock(LOCK_EX=2, LK_LOCK=2)
        native_open = os.open

        def open_for_sync(path, flags, *args, **kwargs):
            # Windows cannot open a directory descriptor for the simulated POSIX sync.
            if foreign == "fcntl" and path == str(self.path.parent):
                path = self.path
                flags = os.O_RDWR
            return native_open(path, flags, *args, **kwargs)

        with (
            patch.dict(sys.modules, {foreign: fake}),
            patch.object(dashboard.os, "name", "posix" if foreign == "fcntl" else "nt"),
            patch.object(dashboard.os, "open", side_effect=open_for_sync),
        ):
            dashboard.report_service_unreachable(path=self.path, now=_CHECKED_AT)
        lock = fake.flock if foreign == "fcntl" else fake.locking
        self.assertEqual(
            lock.call_args.args[1:], (2,) if foreign == "fcntl" else (2, 1)
        )
        self.assertTrue(self.path.with_suffix(".json.lock").exists())
        self.assertEqual(
            dashboard.read_service_state(path=self.path, now=_CHECKED_AT).state,
            "offline",
        )


class LocalDashboardTests(unittest.TestCase):
    def test_platform_paths_and_bind_settings(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            linux = home / "xdg"
            windows = home / "local"
            cases = (
                ("posix", "linux", {}, home / ".config" / "schoen-lab"),
                (
                    "posix",
                    "linux",
                    {"XDG_CONFIG_HOME": str(linux)},
                    linux / "schoen-lab",
                ),
                (
                    "posix",
                    "darwin",
                    {},
                    home / "Library" / "Application Support" / "schoen-lab",
                ),
                (
                    "nt",
                    "win32",
                    {},
                    home / "AppData" / "Local" / "schoen-lab" / "schoen-lab",
                ),
                (
                    "nt",
                    "win32",
                    {"LOCALAPPDATA": str(windows)},
                    windows / "schoen-lab" / "schoen-lab",
                ),
            )
            for os_name, platform, overrides, config_dir in cases:
                with self.subTest(platform=platform, overrides=overrides):
                    config_dir.mkdir(parents=True)
                    with (
                        patch.dict(os.environ, overrides, clear=True),
                        patch.object(
                            dashboard.os.path, "expanduser", return_value=str(home)
                        ),
                        patch.object(dashboard.os, "name", os_name),
                        patch.object(dashboard.sys, "platform", platform),
                    ):
                        self.assertEqual(
                            dashboard.local_dashboard_url(), "http://127.0.0.1:8001"
                        )
                        config = config_dir / "onboard.toml"
                        config.write_text(
                            "[choices] # dashboard\n"
                            'inference_manager_dashboard_port = "9000" # port\n'
                            "inference_manager_dashboard_bind_host = '::'\n"
                            "[other]\ninference_manager_dashboard_port = 9999\n",
                            encoding=_ENCODING,
                        )
                        self.assertEqual(
                            dashboard.local_dashboard_url(), "http://[::1]:9000"
                        )

    def test_invalid_and_partial_config(self):
        cases = (
            ("0.0.0.0", "9001", "http://127.0.0.1:9001"),
            ("192.0.2.10", "9002", "http://192.0.2.10:9002"),
            ("2001:db8::7", "9003", "http://[2001:db8::7]:9003"),
            ("not-an-ip", "9004", "http://127.0.0.1:9004"),
            ("127.0.0.2", "65536", "http://127.0.0.2:8001"),
            ("not-an-ip", "false", "http://127.0.0.1:8001"),
        )
        with tempfile.TemporaryDirectory() as temporary:
            config_dir = Path(temporary) / "schoen-lab"
            config_dir.mkdir()
            with (
                patch.dict(os.environ, {"XDG_CONFIG_HOME": temporary}),
                patch.object(dashboard.os, "name", "posix"),
                patch.object(dashboard.sys, "platform", "linux"),
            ):
                for bind, port, expected in cases:
                    with self.subTest(bind=bind, port=port):
                        (config_dir / "onboard.toml").write_text(
                            f'[choices]\ninference_manager_dashboard_bind_host = "{bind}"\n'
                            f"inference_manager_dashboard_port = {port}\n",
                            encoding=_ENCODING,
                        )
                        self.assertEqual(dashboard.local_dashboard_url(), expected)

    def test_loopback_and_urls(self):
        cases = (
            ("localhost", True),
            ("127.0.0.2:9000", True),
            ("::1", True),
            ("https://[::1]:9000/api", True),
            ("https://fleet.example", False),
            ("[invalid", False),
            ("http://host:bad", False),
            ("ftp://127.0.0.1", False),
        )
        for host, expected in cases:
            with self.subTest(host=host):
                self.assertEqual(dashboard.is_loopback_host(host), expected)
        self.assertEqual(
            dashboard.dashboard_url("::1"), "http://[::1]:8001/api/quota/providers"
        )


class TransportTests(unittest.TestCase):
    def test_transport_distinguishes_connect_and_established_errors(self):
        for error in (
            ConnectionRefusedError(),
            socket.gaierror(),
            TimeoutError(),
            ssl.SSLError(),
            OSError(),
        ):
            with (
                self.subTest(error=type(error)),
                patch.object(http.client, "HTTPConnection") as constructor,
            ):
                connection = constructor.return_value
                connection.connect.side_effect = error
                outcome = dashboard.fetch_observed_or_providers(
                    "dashboard",
                    None,
                    hop=_PRIMARY_HOP,
                    read_timeout=_PRIMARY_READ_TIMEOUT,
                )
                self.assertEqual(outcome.kind, "connect_error")
                self.assertTrue(outcome.reason)
                connection.request.assert_not_called()
                connection.close.assert_called_once()

        for error in (
            TimeoutError(),
            ConnectionResetError(),
            http.client.BadStatusLine("bad"),
        ):
            with (
                self.subTest(error=type(error)),
                patch.object(http.client, "HTTPSConnection") as constructor,
            ):
                connection = constructor.return_value
                connection.getresponse.side_effect = error
                outcome = dashboard.fetch_observed_or_providers(
                    "https://dashboard:443", None, hop="local", read_timeout=20
                )
                self.assertEqual(outcome.kind, "request_error")
                constructor.assert_called_once_with("dashboard", 443, timeout=2.0)
                connection.sock.settimeout.assert_called_once_with(20)
                connection.close.assert_called_once()

    def test_only_unsupported_post_uses_legacy_get(self):
        for code, methods, kind in (
            (200, ["POST"], "ok"),
            (404, ["POST", "GET"], "ok"),
            (405, ["POST", "GET"], "ok"),
            (500, ["POST"], "request_error"),
            (204, ["POST"], "request_error"),
        ):
            with (
                self.subTest(code=code),
                patch.object(http.client, "HTTPConnection") as constructor,
            ):
                connection = constructor.return_value
                connection.getresponse.side_effect = [
                    SimpleNamespace(
                        status=status,
                        read=lambda _size: b'{"providers": []}',
                        close=lambda: None,
                    )
                    for status in (code, 200)
                ]
                outcome = dashboard.fetch_observed_or_providers(
                    "dashboard",
                    {"seven_day": {}},
                    hop=_PRIMARY_HOP,
                    read_timeout=_PRIMARY_READ_TIMEOUT,
                )
                self.assertEqual(outcome.kind, kind)
                requests = connection.request.call_args_list
                self.assertEqual([request.args[0] for request in requests], methods)
                self.assertEqual(
                    json.loads(requests[0].kwargs["body"]),
                    {"rate_limits": {"seven_day": {}}},
                )
                for request in requests:
                    self.assertEqual(
                        request.kwargs["headers"]["X-Quota-Proxy-Hop"], _PRIMARY_HOP
                    )
                    self.assertEqual(
                        request.kwargs["headers"]["User-Agent"], "agent-statusline/1.0"
                    )

    def test_invalid_or_oversize_response(self):
        for body in (b"broken", b"\xff", b"[]", b" " * (512 * 1024 + 1)):
            with (
                self.subTest(length=len(body)),
                patch.object(http.client, "HTTPConnection") as constructor,
            ):
                response = constructor.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = body
                outcome = dashboard.fetch_observed_or_providers(
                    "dashboard", None, hop="", read_timeout=_PRIMARY_READ_TIMEOUT
                )
                self.assertEqual(outcome.kind, "request_error")
                response.read.assert_called_once_with(512 * 1024 + 1)
                self.assertNotIn(
                    "X-Quota-Proxy-Hop",
                    constructor.return_value.request.call_args.kwargs["headers"],
                )

    def test_invalid_target_never_connects(self):
        with patch.object(http.client, "HTTPConnection") as constructor:
            result = dashboard.fetch_observed_or_providers(
                "http://", None, hop=_PRIMARY_HOP, read_timeout=_PRIMARY_READ_TIMEOUT
            )
        self.assertEqual(result.kind, "request_error")
        constructor.assert_not_called()
        with patch.object(socket, "create_connection") as connect:
            invalid_host = dashboard.fetch_observed_or_providers(
                "invalid host",
                None,
                hop=_PRIMARY_HOP,
                read_timeout=_PRIMARY_READ_TIMEOUT,
            )
        self.assertEqual(invalid_host.kind, "request_error")
        connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
