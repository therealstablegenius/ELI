"""Security, isolation, billing, concurrency, and route access-matrix tests for hosted.py."""

import base64
import contextlib
import io
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
import wave
from pathlib import Path
from unittest import mock

import hosted
from tests import eli_fixture


def _make_valid_state(num_banks=None, mixer_limit=16):
    st = eli_fixture.project()
    st["mixer"]["limit"] = mixer_limit
    if num_banks is not None:
        while len(st["banks"]) < num_banks:
            st["banks"].append(None)
            st["lanes"].append(None)
    return st


class HostedTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = hosted.root
        self._orig_origin = hosted.origin
        self._orig_env = os.environ.copy()
        hosted.root = Path(self._tmp.name)
        hosted.origin = "http://127.0.0.1:8754"
        os.environ["ELI_REGISTRATION"] = "reg-secret-123"
        for k in (
            "ELI_STRIPE_KEY",
            "ELI_STRIPE_PRICE",
            "ELI_STRIPE_WEBHOOK",
            "ELI_TEAM_QUOTA_BYTES",
            "ELI_TEAM_MAX_CONCURRENT",
            "ELI_TEAM_MAX_QUEUED",
            "ELI_GLOBAL_MAX_INFLIGHT",
            "ELI_TEAM_QUEUE_TIMEOUT",
        ):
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
        # Attacker without valid device cookie is locked after 10 bad attempts
        attacker = hosted.app.test_client()
        for i in range(10):
            res = attacker.post(
                "/login",
                data={"login": "ALICE", "password": "wrong-password-123"},
                headers=self.headers,
                environ_base={"REMOTE_ADDR": f"10.2.0.{i+1}"},
            )
            self.assertEqual(res.status_code, 403)
        res_locked = attacker.post(
            "/login",
            data={"login": "alice", "password": "alice-password-123"},
            headers=self.headers,
            environ_base={"REMOTE_ADDR": "10.2.0.99"},
        )
        self.assertEqual(res_locked.status_code, 429)
        # Real owner carrying a valid device cookie for alice is NOT locked out
        res_owner_cookie = c.post(
            "/login",
            data={"login": "alice", "password": "alice-password-123"},
            headers=self.headers,
            environ_base={"REMOTE_ADDR": "10.2.0.101"},
        )
        self.assertEqual(res_owner_cookie.status_code, 302)
        res_bob = attacker.post(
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


class TestH2H3Billing(HostedTestBase):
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

    def test_partial_stripe_config_hides_button_and_returns_503(self):
        os.environ["ELI_STRIPE_PRICE"] = "price_only_no_key"
        c, team_id, _ = self._register("owner3")
        home_res = c.get("/")
        self.assertEqual(home_res.status_code, 200)
        self.assertNotIn(b"Manage subscription", home_res.data)
        bill_res = c.post(f"/billing/{team_id}", headers=self.headers)
        self.assertEqual(bill_res.status_code, 503)
        wh_res = c.post("/webhook", data=b"{}")
        self.assertEqual(wh_res.status_code, 503)


class TestH4H5H6H7H8H9(HostedTestBase):
    def test_malformed_save_bodies_return_400_not_500(self):
        c, team_id, _ = self._register("beatmaker")
        bad_payloads = [
            ("null", "application/json"),
            ("not json at all", "text/plain"),
            ("[1, 2, 3]", "application/json"),
            ("{}", "application/json"),
            ('{"state": null, "expected": 0}', "application/json"),
            ('{"state": {"banks": "not-a-list"}, "expected": 0}', "application/json"),
            ('{"state": {"banks": [], "mixer": []}, "expected": 0}', "application/json"),
            (
                '{"state": {"banks": [], "mixer": {"limit": true}}, "expected": 0}',
                "application/json",
            ),
            ('{"state": {"banks": []}, "expected": -1}', "application/json"),
        ]
        for body, ctype in bad_payloads:
            res = c.post(
                f"/studio/{team_id}/BeatA/save",
                data=body,
                content_type=ctype,
                headers=self.headers,
            )
            self.assertEqual(res.status_code, 400, f"Failed for body={body!r}")
            j = res.get_json()
            self.assertIn("error", j)
            self.assertEqual(j["team"], team_id)
            self.assertEqual(j["project"], "BeatA")

    def test_community_plan_rejects_over_16_banks(self):
        c, team_id, _ = self._register("commuser")
        res = c.post(
            f"/studio/{team_id}/BeatBig/save",
            json={"expected": 0, "state": _make_valid_state(num_banks=17)},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.get_json()["team"], team_id)

    def test_security_headers_and_https_host_cookie(self):
        c, team_id, _ = self._register("secuser")
        for path in ("/", f"/studio/{team_id}/Beat1"):
            res = c.get(path)
            self.assertEqual(res.status_code, 200)
            csp = res.headers.get("Content-Security-Policy", "")
            self.assertIn("default-src 'self'", csp)
            self.assertIn("https://checkout.stripe.com", csp)
            self.assertIn("https://billing.stripe.com", csp)
            self.assertIn("frame-ancestors 'none'", csp)
            self.assertEqual(res.headers.get("X-Frame-Options"), "DENY")
            self.assertEqual(res.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(res.headers.get("Cache-Control"), "no-store")
            self.assertEqual(res.headers.get("Referrer-Policy"), "same-origin")
            self.assertEqual(
                res.headers.get("Permissions-Policy"), "microphone=(self), midi=(self)"
            )
            self.assertNotIn("Strict-Transport-Security", res.headers)

        hosted.origin = "https://studio.example.com"
        c_https = hosted.app.test_client()
        res_login = c_https.post(
            "/login",
            data={"login": "secuser", "password": "valid-password-123"},
            headers={"Origin": hosted.origin},
        )
        self.assertEqual(res_login.status_code, 302)
        self.assertIn("Strict-Transport-Security", res_login.headers)
        set_cookie = res_login.headers.get("Set-Cookie", "")
        self.assertTrue(set_cookie.startswith("__Host-eli="))
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("Secure", set_cookie)
        self.assertIn("SameSite=Strict", set_cookie)
        self.assertIn("Path=/", set_cookie)
        self.assertNotIn("Domain=", set_cookie)

    def test_get_load_does_not_create_dirs_or_ledger(self):
        c, team_id, _ = self._register("readonlyuser")
        team_dir = hosted.root / team_id
        self.assertFalse(team_dir.exists())
        res = c.get(f"/studio/{team_id}/FreshBeat/load")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json(), {"revision": 0})
        self.assertFalse(team_dir.exists())

    def test_no_team_db_write_lock_held_during_file_save_and_parallel_teams(self):
        c1, team1, _ = self._register("teamone")
        c2, team2, _ = self._register("teamtwo")
        state = _make_valid_state()

        lock_checked = []
        barrier = threading.Barrier(2, timeout=5)
        real_prepare = hosted.prepare

        def instrumented_prepare(folder, st):
            probe = sqlite3.connect(hosted.root / "team.db", timeout=0.1)
            try:
                probe.execute("BEGIN IMMEDIATE")
                probe.commit()
                lock_checked.append(True)
            finally:
                probe.close()
            barrier.wait()
            return real_prepare(folder, st)

        results = {}

        def do_save(client, tid, key):
            res = client.post(
                f"/studio/{tid}/ParallelBeat/save",
                json={"expected": 0, "state": state},
                headers=self.headers,
            )
            results[key] = res.status_code

        with mock.patch.object(hosted, "prepare", side_effect=instrumented_prepare):
            t1 = threading.Thread(target=do_save, args=(c1, team1, "t1"))
            t2 = threading.Thread(target=do_save, args=(c2, team2, "t2"))
            t1.start()
            t2.start()
            t1.join(timeout=10)
            t2.join(timeout=10)

        self.assertEqual(results, {"t1": 200, "t2": 200})
        self.assertEqual(lock_checked, [True, True])
        # Verify publish wrote project.json and load returns revision 1
        r1 = c1.get(f"/studio/{team1}/ParallelBeat/load")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.get_json()["revision"], 1)

    def test_username_timing_oracle_runs_hash_on_unknown_user(self):
        self._register("knownuser", "known-password-123")
        c = hosted.app.test_client()
        with mock.patch.object(
            hosted, "check_password_hash", wraps=hosted.check_password_hash
        ) as spy:
            res_unknown = c.post(
                "/login",
                data={"login": "nonexistentuser", "password": "some-password-123"},
                headers=self.headers,
            )
            self.assertEqual(res_unknown.status_code, 403)
            self.assertEqual(spy.call_count, 1)


class TestSessionsLimitsAndIsolation(HostedTestBase):
    def test_session_rotation_on_login_and_password_change_invalidation(self):
        c1, team_id, _ = self._register("rotuser", "initial-password-123")
        old_token_1 = c1.get_cookie("eli").value
        c2 = hosted.app.test_client()
        res2 = c2.post(
            "/login",
            data={
                "login": "rotuser",
                "password": "initial-password-123",
                "label": "Phone",
            },
            headers=self.headers,
        )
        self.assertEqual(res2.status_code, 302)

        res_relogin = c1.post(
            "/login",
            data={"login": "rotuser", "password": "initial-password-123"},
            headers=self.headers,
        )
        self.assertEqual(res_relogin.status_code, 302)
        rotated_token = c1.get_cookie("eli").value
        self.assertNotEqual(old_token_1, rotated_token)
        c_stale = hosted.app.test_client()
        c_stale.set_cookie("eli", old_token_1)
        self.assertEqual(c_stale.get(f"/studio/{team_id}/Beat1/load").status_code, 401)
        self.assertEqual(c2.get(f"/studio/{team_id}/Beat1/load").status_code, 200)

        res_pw = c1.post(
            "/password",
            data={
                "current_password": "initial-password-123",
                "new_password": "new-strong-password-456",
            },
            headers=self.headers,
        )
        self.assertEqual(res_pw.status_code, 302)
        new_token = c1.get_cookie("eli").value
        self.assertNotEqual(new_token, rotated_token)
        self.assertEqual(c2.get(f"/studio/{team_id}/Beat1/load").status_code, 401)
        c_prev = hosted.app.test_client()
        c_prev.set_cookie("eli", rotated_token)
        self.assertEqual(c_prev.get(f"/studio/{team_id}/Beat1/load").status_code, 401)
        self.assertEqual(c1.get(f"/studio/{team_id}/Beat1/load").status_code, 200)

        c1.post("/revoke", data={"all": "1"}, headers=self.headers)
        self.assertEqual(c1.get(f"/studio/{team_id}/Beat1/load").status_code, 401)

        c3 = hosted.app.test_client()
        self.assertEqual(
            c3.post(
                "/login",
                data={"login": "rotuser", "password": "initial-password-123"},
                headers=self.headers,
            ).status_code,
            403,
        )
        self.assertEqual(
            c3.post(
                "/login",
                data={"login": "rotuser", "password": "new-strong-password-456"},
                headers=self.headers,
            ).status_code,
            302,
        )

    def test_per_team_storage_quota_and_concurrency_limits(self):
        c1, team1, _ = self._register("quotauser1")
        c2, team2, _ = self._register("quotauser2")
        state = _make_valid_state()

        os.environ["ELI_TEAM_QUOTA_BYTES"] = "50"
        res_quota = c1.post(
            f"/studio/{team1}/BeatQ/save",
            json={"expected": 0, "state": state},
            headers=self.headers,
        )
        self.assertEqual(res_quota.status_code, 413)
        j = res_quota.get_json()
        self.assertEqual(j["team"], team1)
        self.assertEqual(j["quota_bytes"], 50)
        os.environ.pop("ELI_TEAM_QUOTA_BYTES")

        os.environ["ELI_TEAM_MAX_CONCURRENT"] = "1"
        os.environ["ELI_TEAM_MAX_QUEUED"] = "0"
        entered = threading.Event()
        release = threading.Event()
        real_prepare = hosted.prepare

        def slow_prepare(folder, st):
            if folder.parent.name == team1:
                entered.set()
                release.wait(timeout=5)
            return real_prepare(folder, st)

        res_first = {}

        def first_save():
            r = c1.post(
                f"/studio/{team1}/BeatSlow/save",
                json={"expected": 0, "state": state},
                headers=self.headers,
            )
            res_first["status"] = r.status_code

        with mock.patch.object(hosted, "prepare", side_effect=slow_prepare):
            t = threading.Thread(target=first_save)
            t.start()
            self.assertTrue(entered.wait(timeout=5))
            r_dup = c1.post(
                f"/studio/{team1}/BeatOther/save",
                json={"expected": 0, "state": state},
                headers=self.headers,
            )
            self.assertEqual(r_dup.status_code, 429)
            self.assertEqual(r_dup.get_json()["team"], team1)
            r_other_team = c2.post(
                f"/studio/{team2}/BeatOther/save",
                json={"expected": 0, "state": state},
                headers=self.headers,
            )
            self.assertEqual(r_other_team.status_code, 200)
            release.set()
            t.join(timeout=5)
        self.assertEqual(res_first.get("status"), 200)

        # Default settings (max_concurrent=2, max_queued=0, global=3):
        # saturating Team 1 immediately rejects Team 1's 3rd save with 429
        # while Team 2 still completes without waiting.
        os.environ.pop("ELI_TEAM_MAX_CONCURRENT", None)
        os.environ.pop("ELI_TEAM_MAX_QUEUED", None)
        both_in = threading.Barrier(3, timeout=5)
        release2 = threading.Event()
        team1_statuses = []
        real_transition = hosted.transition

        def hold_team1(folder, exp, actor, writer):
            if folder.parent.name == team1:
                both_in.wait()
                release2.wait(timeout=5)
            return real_transition(folder, exp, actor, writer)

        def save_t1(proj):
            r = c1.post(
                f"/studio/{team1}/{proj}/save",
                json={"expected": 0, "state": state},
                headers=self.headers,
            )
            team1_statuses.append(r.status_code)

        with mock.patch.object(hosted, "transition", side_effect=hold_team1):
            ta = threading.Thread(target=save_t1, args=("SatA",))
            tb = threading.Thread(target=save_t1, args=("SatB",))
            ta.start()
            tb.start()
            both_in.wait()
            r_t1_third = c1.post(
                f"/studio/{team1}/SatC/save",
                json={"expected": 0, "state": state},
                headers=self.headers,
            )
            self.assertEqual(r_t1_third.status_code, 429)
            r_t2 = c2.post(
                f"/studio/{team2}/SatOther/save",
                json={"expected": 0, "state": state},
                headers=self.headers,
            )
            self.assertEqual(r_t2.status_code, 200)
            release2.set()
            ta.join(timeout=5)
            tb.join(timeout=5)
        self.assertEqual(team1_statuses, [200, 200])

    def test_body_size_caps_and_path_traversal(self):
        c, team_id, _ = self._register("capuser")
        res_big_login = c.post(
            "/login",
            data="x" * (65 * 1024),
            content_type="application/x-www-form-urlencoded",
            headers=self.headers,
        )
        self.assertEqual(res_big_login.status_code, 413)
        res_big_wh = c.post("/webhook", data=b"a" * (1024 * 1024 + 10))
        self.assertEqual(res_big_wh.status_code, 413)
        for bad_path in (
            f"/studio/{team_id}/../load",
            f"/studio/{team_id}/..%2Fother/load",
            f"/studio/{team_id}/a.b/load",
            f"/studio/{team_id}/assets/../../hosted.py",
            f"/studio/{team_id}/assets/plugins/../ELI.html",
            f"/studio/{team_id}/assets/plugins/%2e%2e/ELI.html",
            f"/studio/{team_id}/assets/unknown.js",
        ):
            r = c.get(bad_path)
            self.assertIn(
                r.status_code, (400, 403, 404), f"Unexpected {r.status_code} for {bad_path}"
            )

    def test_plugin_assets_allowlist_and_studio_plan_gating(self):
        c_comm, team_comm, _ = self._register("plug_comm")
        c_studio, team_studio, _ = self._register("plug_studio")
        with contextlib.closing(hosted.conn()) as db:
            with db:
                db.execute(
                    "update teams set plan='Studio' where id=?", (team_studio,)
                )
        with tempfile.TemporaryDirectory() as tmp_assets:
            base = Path(tmp_assets)
            (base / "plugins" / "preview").mkdir(parents=True)
            (base / "plugins.js").write_text("// plugins")
            (base / "plugins" / "catalog.json").write_text('{"plugins":[]}')
            (base / "plugins" / "free.json").write_text('{"plugins":[]}')
            (base / "plugins" / "studio.json").write_text('{"plugins":["s1"]}')
            (base / "plugins" / "preview" / "grit-808.bin").write_bytes(b"\x01\x02\x03")
            (base / "secret.json").write_text('{"secret":true}')

            with mock.patch.object(hosted, "_ASSETS_DIR", base):
                # Community: catalog, free, plugins.js, preview allowed; studio.json 403
                r_cat = c_comm.get(f"/studio/{team_comm}/assets/plugins/catalog.json")
                self.assertEqual(r_cat.status_code, 200)
                self.assertEqual(r_cat.mimetype, "application/json")
                r_cat.close()
                r_free = c_comm.get(f"/studio/{team_comm}/assets/plugins/free.json")
                self.assertEqual(r_free.status_code, 200)
                r_free.close()
                r_js = c_comm.get(f"/studio/{team_comm}/assets/plugins.js")
                self.assertEqual(r_js.status_code, 200)
                self.assertEqual(r_js.mimetype, "text/javascript")
                r_js.close()
                r_bin = c_comm.get(
                    f"/studio/{team_comm}/assets/plugins/preview/grit-808.bin"
                )
                self.assertEqual(r_bin.status_code, 200)
                self.assertEqual(r_bin.mimetype, "application/octet-stream")
                r_bin.close()
                r_comm_studio = c_comm.get(
                    f"/studio/{team_comm}/assets/plugins/studio.json"
                )
                self.assertEqual(r_comm_studio.status_code, 403)
                self.assertEqual(
                    r_comm_studio.get_json(),
                    {"error": "Studio plugins require a Studio plan", "upgrade": True},
                )
                self.assertEqual(
                    r_comm_studio.headers.get("Cache-Control"), "private, no-store"
                )
                # Studio: catalog and studio.json both 200 with no-store
                r_st_cat = c_studio.get(
                    f"/studio/{team_studio}/assets/plugins/catalog.json"
                )
                self.assertEqual(r_st_cat.status_code, 200)
                r_st_cat.close()
                r_st = c_studio.get(f"/studio/{team_studio}/assets/plugins/studio.json")
                self.assertEqual(r_st.status_code, 200)
                self.assertEqual(r_st.mimetype, "application/json")
                self.assertEqual(r_st.headers.get("Cache-Control"), "no-store")
                r_st.close()
                # Non-allowlisted file returns 404 even if present on disk
                self.assertEqual(
                    c_studio.get(f"/studio/{team_studio}/assets/secret.json").status_code,
                    404,
                )
                # Cross-team studio.json still 403 (membership check first)
                self.assertEqual(
                    c_comm.get(
                        f"/studio/{team_studio}/assets/plugins/studio.json"
                    ).status_code,
                    403,
                )

    def test_structured_500_error_includes_context(self):
        c, team_id, _ = self._register("erruser")
        orig_testing = hosted.app.testing
        hosted.app.testing = False
        try:
            with mock.patch.object(
                hosted, "transition", side_effect=RuntimeError("boom")
            ):
                res = c.post(
                    f"/studio/{team_id}/BoomBeat/save",
                    json={"expected": 0, "state": _make_valid_state()},
                    headers=self.headers,
                )
            self.assertEqual(res.status_code, 500)
            j = res.get_json()
            self.assertEqual(j["error"], "Internal server error")
            self.assertEqual(j["team"], team_id)
            self.assertEqual(j["project"], "BoomBeat")
        finally:
            hosted.app.testing = orig_testing


class TestRouteAccessMatrix(HostedTestBase):
    """Exhaustive route access-check matrix.

    Fails automatically if a new route is added to hosted.py without being listed here.
    """

    EXPECTED_ROUTES = {
        ("/", ("GET",)),
        ("/login", ("POST",)),
        ("/revoke", ("POST",)),
        ("/password", ("POST",)),
        ("/invite/<t>", ("POST",)),
        ("/studio/<t>/assets/<path:asset>", ("GET",)),
        ("/studio/<t>/<name>", ("GET",)),
        ("/studio/<t>/<name>/<op>", ("GET", "POST")),
        ("/billing/<t>", ("POST",)),
        ("/webhook", ("POST",)),
    }

    def test_every_route_enumerated_and_access_checked(self):
        actual_routes = set()
        for rule in hosted.app.url_map.iter_rules():
            if rule.endpoint == "static":
                continue
            methods = tuple(
                sorted(m for m in rule.methods if m not in ("HEAD", "OPTIONS"))
            )
            actual_routes.add((rule.rule, methods))
        self.assertEqual(
            actual_routes,
            self.EXPECTED_ROUTES,
            "Route list changed! Update TestRouteAccessMatrix.EXPECTED_ROUTES and access checks.",
        )

        c_owner, team_a, _ = self._register("owner_a")
        inv_res = c_owner.post(f"/invite/{team_a}", headers=self.headers)
        self.assertEqual(inv_res.status_code, 200)
        code = re.search(
            r"<code>([^<]+)</code>", inv_res.get_data(as_text=True)
        ).group(1)
        c_member, _, _ = self._register("member_a", invite=code)
        c_outsider, _, _ = self._register("outsider_b")
        c_anon = hosted.app.test_client()

        # Anonymous checks
        self.assertEqual(c_anon.get("/").status_code, 200)
        self.assertEqual(c_anon.post("/login", headers=self.headers).status_code, 400)
        self.assertEqual(c_anon.post("/revoke", headers=self.headers).status_code, 401)
        self.assertEqual(c_anon.post("/password", headers=self.headers).status_code, 401)
        self.assertEqual(
            c_anon.post(f"/invite/{team_a}", headers=self.headers).status_code, 401
        )
        self.assertEqual(
            c_anon.get(f"/studio/{team_a}/assets/fflate.js").status_code, 401
        )
        self.assertEqual(c_anon.get(f"/studio/{team_a}/Beat1").status_code, 401)
        self.assertEqual(c_anon.get(f"/studio/{team_a}/Beat1/load").status_code, 401)
        self.assertEqual(
            c_anon.post(
                f"/studio/{team_a}/Beat1/save", json={}, headers=self.headers
            ).status_code,
            401,
        )
        self.assertEqual(
            c_anon.post(f"/billing/{team_a}", headers=self.headers).status_code, 401
        )
        self.assertEqual(c_anon.post("/webhook", data=b"{}").status_code, 503)

        # Wrong-team / outsider checks
        self.assertEqual(
            c_outsider.post(f"/invite/{team_a}", headers=self.headers).status_code, 403
        )
        self.assertEqual(
            c_outsider.get(f"/studio/{team_a}/assets/fflate.js").status_code, 403
        )
        self.assertEqual(c_outsider.get(f"/studio/{team_a}/Beat1").status_code, 403)
        self.assertEqual(
            c_outsider.get(f"/studio/{team_a}/Beat1/load").status_code, 403
        )
        self.assertEqual(
            c_outsider.post(
                f"/studio/{team_a}/Beat1/save",
                json={"expected": 0, "state": _make_valid_state()},
                headers=self.headers,
            ).status_code,
            403,
        )
        self.assertEqual(
            c_outsider.post(f"/billing/{team_a}", headers=self.headers).status_code, 403
        )

        # Non-owner member checks
        self.assertEqual(
            c_member.post(f"/invite/{team_a}", headers=self.headers).status_code, 403
        )
        self.assertEqual(
            c_member.post(f"/billing/{team_a}", headers=self.headers).status_code, 403
        )
        self.assertEqual(c_member.get(f"/studio/{team_a}/Beat1/load").status_code, 200)

        # CSRF / Origin checks on every POST route except /webhook
        post_paths = [
            "/login",
            "/revoke",
            "/password",
            f"/invite/{team_a}",
            f"/studio/{team_a}/Beat1/save",
            f"/billing/{team_a}",
        ]
        for path in post_paths:
            self.assertEqual(
                c_owner.post(path).status_code, 403, f"Missing Origin allowed on {path}"
            )
            self.assertEqual(
                c_owner.post(
                    path, headers={"Origin": "https://evil.example"}
                ).status_code,
                403,
                f"Wrong Origin allowed on {path}",
            )


if __name__ == "__main__":
    unittest.main()
