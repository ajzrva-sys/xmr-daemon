import importlib.util
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "xmr-daemon"
LOADER = SourceFileLoader("xmr_daemon", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
xmr_daemon = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(xmr_daemon)


class ParserTests(unittest.TestCase):
    def test_speed_line_uses_10s_not_max(self):
        result = xmr_daemon.parse_xmrig_line(
            "miner speed 10s/60s/15m 6500.0 6400.0 6300.0 H/s max 7000.0 H/s"
        )
        self.assertEqual(result["hashrate_10s"], 6500.0)
        self.assertEqual(result["hashrate"], 6400.0)
        self.assertEqual(result["hashrate_max"], 7000.0)

    def test_speed_line_strips_ansi(self):
        result = xmr_daemon.parse_xmrig_line(
            "\x1b[1;32mminer\x1b[0m speed 10s/60s/15m 10.0 20.0 30.0 H/s max 40.0 H/s"
        )
        self.assertEqual(result["hashrate_10s"], 10.0)
        self.assertEqual(result["hashrate"], 20.0)

    def test_speed_line_handles_unavailable_averages(self):
        result = xmr_daemon.parse_xmrig_line(
            "miner speed 10s/60s/15m 6500.0 n/a n/a H/s max 7000.0 H/s"
        )
        self.assertEqual(result["hashrate_10s"], 6500.0)
        self.assertEqual(result["hashrate"], 6500.0)
        self.assertEqual(result["hashrate_60s"], 0)

    def test_share_line_uses_rejected_count(self):
        result = xmr_daemon.parse_xmrig_line("accepted (12/3) diff 1000")
        self.assertEqual(result, {"shares_good": 12, "shares_bad": 3})

    def test_log_reader_collects_speed_and_shares(self):
        content = (
            "accepted (12/3) diff 1000\n"
            "miner speed 10s/60s/15m 10.0 20.0 30.0 H/s max 40.0 H/s\n"
        )
        with tempfile.NamedTemporaryFile("w", delete=False) as handle:
            handle.write(content)
            path = handle.name
        try:
            result = xmr_daemon.fetch_from_log(path)
        finally:
            Path(path).unlink()
        self.assertEqual(result["hashrate"], 20.0)
        self.assertEqual(result["shares_good"], 12)
        self.assertEqual(result["shares_bad"], 3)


class ValidationTests(unittest.TestCase):
    def test_normalize_report(self):
        miner_id, report = xmr_daemon.normalize_report({
            "miner_id": "rig-one",
            "hashrate": 1234.5,
            "hashrate_10s": 1250,
            "uptime": 60,
            "shares_good": 4,
            "shares_bad": 0,
            "wallet_suffix": "A1b2C",
        })
        self.assertEqual(miner_id, "rig-one")
        self.assertEqual(report["hashrate"], 1234.5)
        self.assertEqual(report["wallet_suffix"], "A1b2C")

    def test_normalize_report_drops_private_identifiers(self):
        _, report = xmr_daemon.normalize_report({
            "miner_id": "public-alias",
            "hostname": "private-hostname.local",
            "worker_id": "private-worker-id",
            "agent_time": 1234567890,
        })
        self.assertNotIn("hostname", report)
        self.assertNotIn("worker_id", report)
        self.assertNotIn("agent_time", report)

    def test_rejects_invalid_wallet_suffix(self):
        with self.assertRaises(ValueError):
            xmr_daemon.normalize_report({
                "miner_id": "rig-one",
                "wallet_suffix": "too-long",
            })

    def test_rejects_control_characters(self):
        with self.assertRaises(ValueError):
            xmr_daemon.normalize_report({"miner_id": "rig\x1b[2J"})

        with self.assertRaises(ValueError):
            xmr_daemon.normalize_report({"miner_id": "rig\u202e"})

    def test_rejects_negative_hashrate(self):
        with self.assertRaises(ValueError):
            xmr_daemon.normalize_report({"miner_id": "rig", "hashrate": -1})

    def test_rejects_untrusted_hugepage_values(self):
        with self.assertRaises(ValueError):
            xmr_daemon.normalize_report({
                "miner_id": "rig",
                "hugepages": [1, {"nested": True}],
            })

    def test_rejects_non_object(self):
        with self.assertRaises(ValueError):
            xmr_daemon.normalize_report(["not", "an", "object"])

    def test_token_file_requires_private_permissions(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as handle:
            handle.write("a-secure-token-value")
            path = handle.name
        try:
            os.chmod(path, 0o644)
            with self.assertRaises(ValueError):
                xmr_daemon.load_token_file(path)
            os.chmod(path, 0o600)
            self.assertEqual(
                xmr_daemon.load_token_file(path),
                "a-secure-token-value",
            )
        finally:
            Path(path).unlink()

    def test_miner_state_caps_new_miners(self):
        state = xmr_daemon.MinerState()
        with mock.patch.object(xmr_daemon, "MAX_MINERS", 1):
            self.assertTrue(state.report("first", {"hashrate": 1}))
            self.assertTrue(state.report("first", {"hashrate": 2}))
            self.assertFalse(state.report("second", {"hashrate": 3}))


class ControlTests(unittest.TestCase):
    def test_builds_local_systemd_user_command(self):
        miner = {
            "name": "rig-one",
            "method": "systemd-user",
            "unit": "xmrig.service",
        }
        self.assertEqual(
            xmr_daemon.build_control_command(miner, "pause"),
            ["systemctl", "--user", "stop", "xmrig.service"],
        )

    def test_builds_quoted_remote_launchd_command(self):
        miner = {
            "name": "mac-one",
            "host": "192.0.2.10",
            "user": "miner",
            "method": "launchd-system",
            "label": "com.example.xmrig",
            "plist": "/Library/LaunchDaemons/com.example.xmrig.plist",
        }
        self.assertEqual(
            xmr_daemon.build_control_command(miner, "resume"),
            [
                "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=30",
                "miner@192.0.2.10",
                "sudo -n launchctl bootstrap system "
                "/Library/LaunchDaemons/com.example.xmrig.plist",
            ],
        )

    def test_rejects_unknown_control_method(self):
        with self.assertRaises(ValueError):
            xmr_daemon.build_control_command(
                {"name": "rig-one", "method": "shell", "command": "anything"},
                "pause",
            )

    def test_async_launchd_bootout_is_success(self):
        config = {
            "miners": [{
                "name": "mac-one",
                "method": "launchd-system",
                "label": "com.example.xmrig",
                "plist": "/Library/LaunchDaemons/com.example.xmrig.plist",
            }],
        }
        with tempfile.NamedTemporaryFile("w", delete=False) as handle:
            json.dump(config, handle)
            path = handle.name
        completed = mock.Mock(
            returncode=36,
            stdout="",
            stderr="Boot-out failed: 36: Operation now in progress\n",
        )
        try:
            with mock.patch.object(xmr_daemon.subprocess, "run", return_value=completed):
                results = xmr_daemon.run_control_action(path, "pause")
        finally:
            Path(path).unlink()
        self.assertTrue(results[0]["ok"])


class CliTests(unittest.TestCase):
    def test_server_defaults_to_localhost_only(self):
        with mock.patch.object(
            xmr_daemon.sys, "argv", ["xmr-daemon", "serve"]
        ), mock.patch.object(xmr_daemon, "run_server") as run_server:
            xmr_daemon.main()
        run_server.assert_called_once_with(["127.0.0.1"], 9696, None)

    def test_server_accepts_repeated_exact_bind_addresses(self):
        argv = [
            "xmr-daemon", "serve",
            "--host", "127.0.0.1",
            "--host", "192.168.1.10",
        ]
        with mock.patch.object(xmr_daemon.sys, "argv", argv), mock.patch.object(
            xmr_daemon, "run_server"
        ) as run_server:
            xmr_daemon.main()
        run_server.assert_called_once_with(
            ["127.0.0.1", "192.168.1.10"], 9696, None
        )

    def test_dashboard_defaults_to_localhost(self):
        argv = ["xmr-daemon", "watch", "--plain"]
        with mock.patch.object(xmr_daemon.sys, "argv", argv), mock.patch.object(
            xmr_daemon, "plain_watch"
        ) as plain_watch:
            xmr_daemon.main()
        plain_watch.assert_called_once_with("localhost:9696", 3, None, None)

    def test_agent_requires_public_alias(self):
        argv = ["xmr-daemon", "agent"]
        with mock.patch.object(xmr_daemon.sys, "argv", argv), mock.patch.object(
            xmr_daemon.sys, "stderr"
        ), self.assertRaises(SystemExit) as context:
            xmr_daemon.main()
        self.assertEqual(context.exception.code, 2)

    def test_agent_uses_explicit_public_alias(self):
        argv = ["xmr-daemon", "agent", "--name", "office-mac"]
        with mock.patch.object(xmr_daemon.sys, "argv", argv), mock.patch.object(
            xmr_daemon, "run_agent"
        ) as run_agent:
            xmr_daemon.main()
        run_agent.assert_called_once_with(
            "localhost:9696", "127.0.0.1", 8080, 3,
            "office-mac", None, None, None,
        )


class XmrigHandler(xmr_daemon.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({
            "hashrate": {"total": [4100.0, 4000.0, None]},
            "uptime": 120,
            "results": {
                "shares_good": 8,
                "shares_bad": 1,
                "diff_current": 75000,
            },
            "algo": "rx/0",
            "worker_id": "fixture-rig",
            "hugepages": [1, 1],
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


class XmrigApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = xmr_daemon.ThreadingHTTPServer(("127.0.0.1", 0), XmrigHandler)
        cls.server.daemon_threads = True
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def test_fetches_xmrig_summary(self):
        report = xmr_daemon.fetch_xmrig("127.0.0.1", self.server.server_port)
        self.assertEqual(report["hashrate"], 4000.0)
        self.assertEqual(report["hashrate_10s"], 4100.0)
        self.assertEqual(report["shares_good"], 8)
        self.assertEqual(report["worker_id"], "fixture-rig")


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = xmr_daemon.ThreadingHTTPServer(
            ("127.0.0.1", 0), xmr_daemon.RequestHandler
        )
        cls.server.daemon_threads = True
        cls.server.auth_token = None
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        xmr_daemon.state = xmr_daemon.MinerState()

    def request(self, path, payload=None, token=None):
        data = None if payload is None else json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=headers,
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, json.loads(response.read())

    def test_health(self):
        status, body = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "ok"})

    def test_token_protects_stats_and_reports_but_not_health(self):
        self.server.auth_token = "test-token-value"
        try:
            status, body = self.request("/health")
            self.assertEqual(status, 200)
            self.assertEqual(body, {"status": "ok"})

            with self.assertRaises(urllib.error.HTTPError) as context:
                self.request("/stats")
            self.assertEqual(context.exception.code, 401)
            context.exception.close()

            status, body = self.request("/report", {
                "miner_id": "authenticated-rig",
                "hashrate": 100,
            }, token="test-token-value")
            self.assertEqual(status, 200)
            self.assertEqual(body["miners"], 1)

            status, body = self.request("/stats", token="test-token-value")
            self.assertEqual(status, 200)
            self.assertEqual(body["miner_count"], 1)
        finally:
            self.server.auth_token = None

    def test_report_then_stats(self):
        status, body = self.request("/report", {
            "miner_id": "test-rig",
            "hashrate": 4200,
            "hashrate_10s": 4300,
            "uptime": 30,
        })
        self.assertEqual(status, 200)
        self.assertEqual(body["miners"], 1)

        _, stats = self.request("/stats")
        self.assertEqual(stats["miner_count"], 1)
        self.assertEqual(stats["combined_hashrate"], 4200)

    def test_rejects_bad_report(self):
        with self.assertRaises(urllib.error.HTTPError) as context:
            self.request("/report", {"miner_id": "bad-rig", "hashrate": "fast"})
        self.assertEqual(context.exception.code, 422)
        context.exception.close()

    def test_rejects_invalid_utf8(self):
        request = urllib.request.Request(
            self.base_url + "/report",
            data=b"\xff",
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as context:
            urllib.request.urlopen(request, timeout=2)
        self.assertEqual(context.exception.code, 400)
        context.exception.close()


if __name__ == "__main__":
    unittest.main()
