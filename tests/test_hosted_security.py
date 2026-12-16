"""Hosted server security tests (H1 login rate limiting, H2 duplicate billing protection)."""

import contextlib
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import hosted


class HostedTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = hosted.root
        self._orig_origin = hosted.origin
        self._orig_env = os.environ.copy()
        hosted.root = Path(self._tmp.name)
        hosted.origin = "http://127.0.0.1:8754"
        os.environ["ELI_REGISTRATION"] = "reg-secret-123"
        for k in ("ELI_STRIPE_KEY", "ELI_STRIPE_PRICE", "ELI_STRIPE_WEBHOOK"):
            os.environ.pop(k, None)
        with contextlib.closing(hosted.conn()) as db:
            with db:
                hosted._init_db(db)
        self.headers = {"Origin": hosted.origin}

    def tearDown(self):
        hosted.root = self._orig_root
        hosted.origin = self._orig_origin
        os.environ.clear()
        os.environ.update(self._orig_env)
        self._tmp.cleanup()

    def _register(
        self,
        login,
        password="valid-password-123",
        invite="reg-secret-123",
        ip="127.0.0.1",
    ):
        c = hosted.app.test_client()
        res = c.post(
            "/login",
            data={
                "login": login,
                "password": password,
                "invite": invite,
                "label": "TestDev",
            },
            headers=self.headers,
            environ_base={"REMOTE_ADDR": ip},
        )
        self.assertEqual(res.status_code, 302)
        with contextlib.closing(hosted.conn()) as db:
            row = db.execute(
                "select teams.id as team_id, accounts.id as user_id "
                "from accounts join members on members.user=accounts.id "
                "join teams on teams.id=members.team where accounts.login=?",
                (login.lower(),),
            ).fetchone()
        return c, row["team_id"], row["user_id"]


class TestH1LoginRateLimiting(HostedTestBase):
    def test_ip_lockout_does_not_block_other_ip_or_account(self):
        self._register("alice", "alice-password-123", ip="10.0.0.99")
        attacker = hosted.app.test_client()
        for i in range(50):
            res = attacker.post(
                "/login",
                data={"login": f"user{i:03d}", "password": "wrong-password-123"},
                headers=self.headers,
                environ_base={"REMOTE_ADDR": "10.0.0.1"},
            )
            self.assertEqual(res.status_code, 403)
        res51 = attacker.post(
            "/login",
            data={"login": "user999", "password": "wrong-password-123"},
            headers=self.headers,
            environ_base={"REMOTE_ADDR": "10.0.0.1"},
        )
        self.assertEqual(res51.status_code, 429)
        legit = hosted.app.test_client()
        res_ok = legit.post(
            "/login",
            data={"login": "alice", "password": "alice-password-123"},
            headers=self.headers,
            environ_base={"REMOTE_ADDR": "10.0.0.2"},
        )
        self.assertEqual(res_ok.status_code, 302)

    def test_per_account_lockout_case_normalized_and_cleared_on_success(self):
        self._register("alice", "alice-password-123", ip="10.0.0.10")
        self._register("bob", "bob-password-1234", ip="10.0.0.11")
        c = hosted.app.test_client()
        for i in range(9):
            res = c.post(
                "/login",
                data={
                    "login": "Alice" if i % 2 else "ALICE",
                    "password": "wrong-password-123",
                },
                headers=self.headers,
                environ_base={"REMOTE_ADDR": f"10.1.0.{i+1}"},
            )
            self.assertEqual(res.status_code, 403)
        res_ok = c.post(
            "/login",
            data={"login": "alice", "password": "alice-password-123"},
            headers=self.headers,
            environ_base={"REMOTE_ADDR": "10.1.0.50"},
        )
        self.assertEqual(res_ok.status_code, 302)
        with contextlib.closing(hosted.conn()) as db:
            cnt = db.execute(
                "select count(*) from attempts where key='login:alice'"
            ).fetchone()[0]
        self.assertEqual(cnt, 0)
        for i in range(10):
            res = c.post(
                "/login",
                data={"login": "ALICE", "password": "wrong-password-123"},
                headers=self.headers,
                environ_base={"REMOTE_ADDR": f"10.2.0.{i+1}"},
            )
            self.assertEqual(res.status_code, 403)
        res_locked = c.post(
            "/login",
            data={"login": "alice", "password": "alice-password-123"},
            headers=self.headers,
            environ_base={"REMOTE_ADDR": "10.2.0.99"},
        )
        self.assertEqual(res_locked.status_code, 429)
        res_bob = c.post(
            "/login",
            data={"login": "bob", "password": "bob-password-1234"},
            headers=self.headers,
            environ_base={"REMOTE_ADDR": "10.2.0.100"},
        )
        self.assertEqual(res_bob.status_code, 302)

    def test_xff_ignored_without_trust_proxy_and_old_attempts_purged(self):
        with contextlib.closing(hosted.conn()) as db:
            with db:
                db.execute(
                    "insert into attempts(key, at) values(?, ?)",
                    ("login:olduser", time.time() - 1000),
                )
        c = hosted.app.test_client()
        for i in range(50):
            res = c.post(
                "/login",
                data={"login": f"xffuser{i}", "password": "wrong-password-123"},
                headers={**self.headers, "X-Forwarded-For": f"203.0.113.{i+1}"},
                environ_base={"REMOTE_ADDR": "198.51.100.7"},
            )
            self.assertEqual(res.status_code, 403)
        res51 = c.post(
            "/login",
            data={"login": "xffuser99", "password": "wrong-password-123"},
            headers={**self.headers, "X-Forwarded-For": "203.0.113.200"},
            environ_base={"REMOTE_ADDR": "198.51.100.7"},
        )
        self.assertEqual(res51.status_code, 429)
        with contextlib.closing(hosted.conn()) as db:
            old_cnt = db.execute(
                "select count(*) from attempts where key='login:olduser'"
            ).fetchone()[0]
        self.assertEqual(old_cnt, 0)

    def test_legacy_attempts_schema_migrates_cleanly(self):
        with tempfile.TemporaryDirectory() as d:
            db = sqlite3.connect(Path(d) / "team.db")
            try:
                db.execute("CREATE TABLE attempts(at INTEGER)")
                db.execute("INSERT INTO attempts VALUES(12345)")
                db.commit()
                hosted._init_db(db)
                cols = {
                    r[1] for r in db.execute("PRAGMA table_info(attempts)").fetchall()
                }
                self.assertIn("key", cols)
                self.assertIn("at", cols)
            finally:
                db.close()


class TestH2DuplicateBilling(HostedTestBase):
    def _make_fake_stripe(self, sub_statuses):
        fake = types.SimpleNamespace()
        fake.api_key = None
        fake.created_checkout = []
        fake.created_portal = []

        class _Customer:
            @staticmethod
            def create(**kwargs):
                return types.SimpleNamespace(id="cus_test_123")

        class _SubList:
            def __init__(self, statuses):
                self._subs = [types.SimpleNamespace(status=s) for s in statuses]

            def auto_paging_iter(self):
                return iter(self._subs)

        class _Subscription:
            @staticmethod
            def list(**kwargs):
                return _SubList(sub_statuses)

        class _PortalSession:
            @staticmethod
            def create(**kwargs):
                fake.created_portal.append(kwargs)
                return types.SimpleNamespace(
                    url="https://billing.stripe.com/session/portal"
                )

        class _CheckoutSession:
            @staticmethod
            def create(**kwargs):
                fake.created_checkout.append(kwargs)
                return types.SimpleNamespace(
                    url="https://checkout.stripe.com/session/new"
                )

        fake.Customer = _Customer
        fake.Subscription = _Subscription
        fake.billing_portal = types.SimpleNamespace(Session=_PortalSession)
        fake.checkout = types.SimpleNamespace(Session=_CheckoutSession)
        return fake

    def test_past_due_subscription_redirects_to_portal_not_checkout(self):
        os.environ["ELI_STRIPE_KEY"] = "sk_test_fake"
        os.environ["ELI_STRIPE_PRICE"] = "price_test_fake"
        os.environ["ELI_STRIPE_WEBHOOK"] = "whsec_test_fake"
        c, team_id, _ = self._register("owner1")
        fake_stripe = self._make_fake_stripe(["past_due"])
        with mock.patch.dict(sys.modules, {"stripe": fake_stripe}):
            res = c.post(f"/billing/{team_id}", headers=self.headers)
        self.assertEqual(res.status_code, 303)
        self.assertEqual(
            res.headers["Location"], "https://billing.stripe.com/session/portal"
        )
        self.assertEqual(len(fake_stripe.created_portal), 1)
        self.assertEqual(len(fake_stripe.created_checkout), 0)

    def test_canceled_subscription_creates_checkout_with_idempotency_key(self):
        os.environ["ELI_STRIPE_KEY"] = "sk_test_fake"
        os.environ["ELI_STRIPE_PRICE"] = "price_test_fake"
        os.environ["ELI_STRIPE_WEBHOOK"] = "whsec_test_fake"
        c, team_id, _ = self._register("owner2")
        fake_stripe = self._make_fake_stripe(["canceled", "incomplete_expired"])
        with mock.patch.dict(sys.modules, {"stripe": fake_stripe}):
            res = c.post(f"/billing/{team_id}", headers=self.headers)
        self.assertEqual(res.status_code, 303)
        self.assertEqual(
            res.headers["Location"], "https://checkout.stripe.com/session/new"
        )
        self.assertEqual(len(fake_stripe.created_checkout), 1)
        kwargs = fake_stripe.created_checkout[0]
        self.assertEqual(kwargs["client_reference_id"], team_id)
        self.assertTrue(
            kwargs["idempotency_key"].startswith(f"eli-checkout-{team_id}-")
        )


if __name__ == "__main__":
    unittest.main()
