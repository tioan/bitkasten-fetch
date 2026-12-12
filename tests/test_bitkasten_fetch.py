import contextlib
import io
import os
import stat
import sys
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import mock_bitkasten as mock  # noqa: E402

from bitkasten_fetch import cli  # noqa: E402
from bitkasten_fetch.auth import AuthError, Keycloak  # noqa: E402
from bitkasten_fetch.store import Store  # noqa: E402


class MockTest(unittest.TestCase):
    def setUp(self):
        self.server, self.mock = mock.serve(0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{port}"
        self.issuer = f"{self.base}{mock.REALM}"
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.target = Path(self.tmp.name) / "inbox"
        self.metrics = Path(self.tmp.name) / "bitkasten.prom"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def kc(self):
        return Keycloak(issuer=self.issuer)

    def seed_login(self):
        tokens = self.kc().login(mock.USERNAME, mock.PASSWORD, lambda: mock.OTP)
        Store(self.state_dir).write_token(tokens.refresh_token)
        return tokens

    def fetch(self, *extra):
        return cli.main(
            [
                "--state-dir", str(self.state_dir),
                "--base-url", self.base,
                "--issuer", self.issuer,
                "fetch",
                "--target-dir", str(self.target),
                "--metrics-file", str(self.metrics),
                "--metrics-prefix", "t_",
                "--delay", "0",
                *extra,
            ]
        )  # fmt: skip

    def metric(self, name):
        for line in self.metrics.read_text().splitlines():
            if line.startswith(f"t_bitkasten_fetch_{name} "):
                return int(line.split()[1])
        raise KeyError(name)


class LoginTest(MockTest):
    def test_login_with_otp_gives_offline_token(self):
        tokens = self.seed_login()
        self.assertEqual(tokens.refresh_type, "Offline")

    def test_login_without_otp(self):
        self.mock.otp_required = False
        asked = []
        tokens = self.kc().login(mock.USERNAME, mock.PASSWORD, lambda: asked.append(1) or "x")
        self.assertEqual(asked, [])
        self.assertTrue(tokens.access_token)

    def test_cli_login_from_stdin(self):
        import io
        from unittest import mock as um

        stdin = io.StringIO(f"{mock.PASSWORD}\n{mock.OTP}\n")
        with um.patch("sys.stdin", stdin), um.patch("sys.stdout", io.StringIO()):
            rc = cli.main(
                ["--state-dir", str(self.state_dir), "--issuer", self.issuer,
                 "login", "--stdin", "--username", mock.USERNAME]
            )  # fmt: skip
        self.assertEqual(rc, 0)
        self.assertTrue(Store(self.state_dir).read_token())

    def test_wrong_password(self):
        with self.assertRaisesRegex(AuthError, "Invalid username or password"):
            self.kc().login(mock.USERNAME, "wrong", lambda: mock.OTP)

    def test_wrong_otp(self):
        with self.assertRaisesRegex(AuthError, "Invalid authenticator code"):
            self.kc().login(mock.USERNAME, mock.PASSWORD, lambda: "000000")


class FetchTest(MockTest):
    def test_fetch_all_then_nothing(self):
        self.seed_login()
        old = Store(self.state_dir).read_token()
        self.assertEqual(self.fetch(), 0)
        files = sorted(p.name for p in self.target.iterdir())
        self.assertEqual(files, ["Payslip_2025-12.pdf", "Payslip_2026-01.pdf", "Payslip_2026-02.pdf"])
        for p in self.target.iterdir():
            self.assertTrue(p.read_bytes().startswith(b"%PDF-"))
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o640)
        # The rotated token was stored, the old one is spent.
        self.assertNotEqual(Store(self.state_dir).read_token(), old)
        self.assertEqual(stat.S_IMODE(Store(self.state_dir).token_file.stat().st_mode), 0o600)
        self.assertEqual(self.metric("downloaded"), 3)
        self.assertEqual(self.metric("documents"), 3)
        self.assertEqual(self.metric("auth_ok"), 1)
        self.assertEqual(self.metric("offline_token"), 1)
        self.assertGreater(self.metric("last_success_timestamp_seconds"), 1_000_000_000)

        # Files consumed and removed by paperless must not come back.
        for p in self.target.iterdir():
            p.unlink()
        self.assertEqual(self.fetch(), 0)
        self.assertEqual(list(self.target.iterdir()), [])
        self.assertEqual(self.metric("downloaded"), 0)
        self.assertEqual(self.metric("downloaded_total"), 3)
        self.assertEqual(len(self.mock.downloads), 3)

    def test_new_document_later(self):
        self.seed_login()
        self.assertEqual(self.fetch(), 0)
        item = dict(self.mock.folders["root"]["items"][0], identifier="doc0004", name="Payslip_2026-03.pdf")
        self.mock.folders["clip"]["items"].append(item)
        self.assertEqual(self.fetch(), 0)
        self.assertEqual(self.metric("downloaded"), 1)
        self.assertTrue((self.target / "Payslip_2026-03.pdf").exists())

    def test_name_collision_keeps_both(self):
        self.seed_login()
        self.target.mkdir()
        (self.target / "Payslip_2026-01.pdf").write_bytes(b"older file")
        self.assertEqual(self.fetch(), 0)
        self.assertEqual((self.target / "Payslip_2026-01.pdf").read_bytes(), b"older file")
        self.assertTrue((self.target / "Payslip_2026-01-doc0001.pdf").exists())

    def test_without_rotation(self):
        self.mock.rotate = False
        self.seed_login()
        old = Store(self.state_dir).read_token()
        self.assertEqual(self.fetch(), 0)
        self.assertEqual(Store(self.state_dir).read_token(), old)
        self.assertEqual(self.fetch(), 0)

    def test_mark_fetched_downloads_nothing(self):
        self.seed_login()
        self.assertEqual(self.fetch("--mark-fetched"), 0)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.mock.downloads, [])
        self.assertEqual(len(Store(self.state_dir).read_state()["documents"]), 3)
        self.assertEqual(self.fetch(), 0)
        self.assertEqual(self.mock.downloads, [])

    def test_dry_run_records_nothing(self):
        self.seed_login()
        self.assertEqual(self.fetch("--dry-run"), 0)
        self.assertEqual(self.mock.downloads, [])
        self.assertEqual(Store(self.state_dir).read_state()["documents"], {})

    def test_revoked_token_exit_2(self):
        self.seed_login()
        self.mock.refresh_tokens.clear()
        self.assertEqual(self.fetch(), cli.EXIT_AUTH)
        self.assertEqual(self.metric("auth_ok"), 0)
        self.assertEqual(self.metric("last_run_ok"), 0)

    def test_no_token_exit_2(self):
        self.assertEqual(self.fetch(), cli.EXIT_AUTH)
        self.assertEqual(self.metric("auth_ok"), 0)

    def test_api_error_exit_1_keeps_last_success(self):
        self.seed_login()
        self.assertEqual(self.fetch(), 0)
        last = self.metric("last_success_timestamp_seconds")
        self.mock.fail_api = True  # the archive answers 500
        self.assertEqual(self.fetch(), cli.EXIT_ERROR)
        self.assertEqual(self.metric("last_run_ok"), 0)
        self.assertEqual(self.metric("auth_ok"), 1)
        self.assertEqual(self.metric("last_success_timestamp_seconds"), last)


    def test_metrics_label(self):
        self.seed_login()
        self.assertEqual(self.fetch("--metrics-label", "account=alice"), 0)
        self.assertIn('t_bitkasten_fetch_auth_ok{account="alice"} 1', self.metrics.read_text().splitlines())

    def test_bad_metrics_label(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.fetch("--metrics-label", "__name__=x")


class HelpersTest(unittest.TestCase):
    def test_safe_filename(self):
        self.assertEqual(cli.safe_filename("../../etc/passwd", "application/pdf"), "passwd.pdf")
        self.assertEqual(cli.safe_filename("a\x00b\nc.pdf", "application/pdf"), "a_b_c.pdf")
        self.assertEqual(cli.safe_filename("..", ""), "document")
        self.assertEqual(cli.safe_filename("x.PDF", "application/pdf"), "x.PDF")

    def test_status_without_state(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(cli.main(["--state-dir", os.path.join(d, "s"), "status"]), cli.EXIT_AUTH)



class DefaultStateDir(unittest.TestCase):
    def state_dir(self, **env):
        env = {"HOME": "/home/alice", **env}
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            return cli.default_state_dir()

    def test_absolute_xdg_state_home(self):
        self.assertEqual(self.state_dir(XDG_STATE_HOME="/srv/state"), Path("/srv/state/bitkasten-fetch"))

    def test_unset_empty_or_relative_xdg_state_home(self):
        expected = Path("/home/alice/.local/state/bitkasten-fetch")
        self.assertEqual(self.state_dir(), expected)
        for value in ("", "state", "./state", "~/state"):
            self.assertEqual(self.state_dir(XDG_STATE_HOME=value), expected)

    def test_own_variable_wins(self):
        self.assertEqual(self.state_dir(BITKASTEN_FETCH_STATE_DIR="/var/lib/bf"), Path("/var/lib/bf"))


if __name__ == "__main__":
    unittest.main()
