"""Optional invitation-only team service, isolated from desktop media and credentials."""

import os, time, sqlite3, secrets, re, hashlib, json, shutil, threading
from pathlib import Path
from flask import (
    Flask,
    g,
    request,
    abort,
    redirect,
    render_template_string,
    make_response,
    jsonify,
)
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import generate_password_hash, check_password_hash
from core.disk_store import save, load, prepare, publish
from eli_saas_core import transition, revision

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 80 * 1024**2
if os.getenv("ELI_TRUST_PROXY") == "1":
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)
root = Path(os.getenv("ELI_TEAM_HOME", str(Path.home() / "ELITeams")))
root.mkdir(parents=True, exist_ok=True)
origin = os.getenv("ELI_TEAM_ORIGIN", "http://127.0.0.1:8754")

ATTEMPT_WINDOW_LOGIN = 900
ATTEMPT_LIMIT_LOGIN = 10
ATTEMPT_WINDOW_IP = 60
ATTEMPT_LIMIT_IP = 50
ATTEMPT_WINDOW_GLOBAL = 60
ATTEMPT_LIMIT_GLOBAL = 1000
SMALL_BODY_LIMIT = 64 * 1024
WEBHOOK_BODY_LIMIT = 1024 * 1024
DEFAULT_TEAM_QUOTA_BYTES = 512 * 1024 * 1024
DEFAULT_TEAM_MAX_CONCURRENT = 2
DEFAULT_TEAM_MAX_QUEUED = 0
DEFAULT_GLOBAL_MAX_INFLIGHT = 3
DEFAULT_TEAM_QUEUE_TIMEOUT = 15
_DUMMY_HASH = generate_password_hash(secrets.token_hex(32))
_WARNED_UNTRUSTED_XFF = False
_ASSETS_DIR = Path(__file__).parent / "assets"
_ASSET_ALLOWLIST = re.compile(
    r"(panel[0-3]\.webp|fflate\.js|fflate-LICENSE\.txt|cloud\.js|plugins\.js"
    r"|plugins/(catalog|free|studio)\.json|plugins/preview/[a-z0-9-]+\.bin)"
)


def _env_int(name, default, minimum=0):
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        val = int(raw)
    except ValueError:
        return default
    return max(minimum, val)


def _team_storage_bytes(team_dir):
    if not team_dir.exists():
        return 0
    total = 0
    for p in team_dir.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total


class _TeamComputeLimiter:
    def __init__(self):
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._teams = {}
        self._global_active = 0

    def acquire(
        self, team_id, max_concurrent, max_queued, timeout, max_global=DEFAULT_GLOBAL_MAX_INFLIGHT
    ):
        with self._lock:
            state = self._teams.get(team_id)
            if state is None:
                state = {"active": 0, "queued": 0}
                self._teams[team_id] = state
            if state["active"] < max_concurrent and self._global_active < max_global:
                state["active"] += 1
                self._global_active += 1
                return "acquired"
            if state["queued"] >= max_queued:
                if state["active"] == 0 and state["queued"] == 0:
                    self._teams.pop(team_id, None)
                return "rejected"
            state["queued"] += 1
            deadline = time.monotonic() + timeout
            try:
                while (
                    state["active"] >= max_concurrent
                    or self._global_active >= max_global
                ):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return "timeout"
                    self._cond.wait(remaining)
                state["active"] += 1
                self._global_active += 1
                return "acquired"
            finally:
                state["queued"] -= 1
                if state["active"] == 0 and state["queued"] == 0:
                    self._teams.pop(team_id, None)

    def release(self, team_id):
        with self._lock:
            state = self._teams.get(team_id)
            if state is None:
                return
            state["active"] = max(0, state["active"] - 1)
            self._global_active = max(0, self._global_active - 1)
            if state["active"] == 0 and state["queued"] == 0:
                self._teams.pop(team_id, None)
            self._cond.notify_all()


_team_limiter = _TeamComputeLimiter()


def conn():
    db = sqlite3.connect(root / "team.db", timeout=15)
    db.row_factory = sqlite3.Row
    return db


def _init_db(db):
    db.executescript("""
 CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY, login TEXT UNIQUE, password TEXT);
 CREATE TABLE IF NOT EXISTS teams(id TEXT PRIMARY KEY,title TEXT,owner TEXT,customer TEXT UNIQUE,plan TEXT DEFAULT 'Community');
 CREATE TABLE IF NOT EXISTS members(team TEXT,user TEXT,PRIMARY KEY(team,user));
 CREATE TABLE IF NOT EXISTS devices(token TEXT PRIMARY KEY,user TEXT,label TEXT,expires INTEGER);
 CREATE TABLE IF NOT EXISTS invites(token TEXT PRIMARY KEY,team TEXT,expires INTEGER);
 CREATE TABLE IF NOT EXISTS attempts(key TEXT, at INTEGER);
 """)
    cols = {r[1] for r in db.execute("PRAGMA table_info(attempts)").fetchall()}
    if "key" not in cols:
        db.executescript("""
 DROP TABLE attempts;
 CREATE TABLE attempts(key TEXT, at INTEGER);
 """)
    db.executescript("""
 CREATE INDEX IF NOT EXISTS idx_attempts_key_at ON attempts(key, at);
 CREATE INDEX IF NOT EXISTS idx_attempts_at ON attempts(at);
 """)


_startup_db = conn()
try:
    with _startup_db:
        _init_db(_startup_db)
finally:
    _startup_db.close()


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def uid():
    return secrets.token_hex(16)


def _cookie_name():
    return "__Host-eli" if origin.startswith("https:") else "eli"


def _billing_config():
    key = os.environ.get("ELI_STRIPE_KEY")
    price = os.environ.get("ELI_STRIPE_PRICE")
    webhook_secret = os.environ.get("ELI_STRIPE_WEBHOOK")
    if key and price and webhook_secret:
        return key, price, webhook_secret
    return None


def _error_response(message, status, **context):
    body = {"error": message}
    for k, v in context.items():
        if v is not None:
            body[k] = v
    return jsonify(body), status


def _safe_project_folder(t, name):
    if not re.fullmatch("[A-Za-z0-9 _-]{1,60}", name) or not name.strip():
        abort(400)
    team_dir = (root / t).resolve()
    if not team_dir.is_relative_to(root.resolve()) or team_dir == root.resolve():
        abort(403)
    folder = (team_dir / name).resolve()
    if not folder.is_relative_to(team_dir) or folder == team_dir:
        abort(400)
    return team_dir, folder


@app.errorhandler(Exception)
def handle_unexpected_error(err):
    if isinstance(err, HTTPException):
        return err
    ctx = getattr(g, "error_context", {})
    app.logger.exception("Unhandled error (context=%s)", ctx)
    return _error_response("Internal server error", 500, **ctx)


@app.before_request
def gate():
    g.error_context = {}
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.path != "/webhook" and request.headers.get("Origin") != origin:
            abort(403)
        if request.path == "/webhook":
            if (
                request.content_length is not None
                and request.content_length > WEBHOOK_BODY_LIMIT
            ):
                abort(413)
        elif not request.path.endswith("/save"):
            if (
                request.content_length is not None
                and request.content_length > SMALL_BODY_LIMIT
            ):
                abort(413)
    g.db = conn()
    raw_cookie = (
        request.cookies.get("__Host-eli") or request.cookies.get("eli", "")
        if origin.startswith("https:")
        else request.cookies.get("eli", "")
    )
    g.token = digest(raw_cookie)
    g.user = g.db.execute(
        "select user from devices where token=? and expires>?", (g.token, time.time())
    ).fetchone()
    if request.path not in ("/", "/login", "/webhook") and not g.user:
        abort(401)
    if g.user:
        g.user = g.user[0]


@app.teardown_request
def close(error):
    if "db" in g:
        g.db.close()


@app.after_request
def headers(res):
    if "no-store" not in res.headers.get("Cache-Control", ""):
        res.headers["Cache-Control"] = "no-store"
    res.headers["X-Frame-Options"] = "DENY"
    res.headers["X-Content-Type-Options"] = "nosniff"
    res.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' blob:; "
        "worker-src 'self' blob:; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "media-src 'self' blob: data:; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'none'; "
        "frame-ancestors 'none'; "
        "form-action 'self' https://checkout.stripe.com https://billing.stripe.com"
    )
    res.headers["Referrer-Policy"] = "same-origin"
    res.headers["Permissions-Policy"] = "microphone=(self), midi=(self)"
    if origin.startswith("https:"):
        res.headers["Strict-Transport-Security"] = (
            "max-age=63072000; includeSubDomains"
        )
    return res


def _record_failed_attempt(login_key, ip_key, now):
    with g.db:
        g.db.executemany(
            "insert into attempts(key, at) values(?, ?)",
            [(login_key, now), (ip_key, now)],
        )


@app.post("/login")
def login():
    global _WARNED_UNTRUSTED_XFF
    f = request.form
    name = f.get("login", "").lower()
    pw = f.get("password", "")
    if not re.fullmatch("[a-z0-9_-]{3,40}", name) or not 12 <= len(pw) <= 200:
        abort(400)
    if (
        not _WARNED_UNTRUSTED_XFF
        and os.getenv("ELI_TRUST_PROXY") != "1"
        and request.headers.get("X-Forwarded-For")
    ):
        _WARNED_UNTRUSTED_XFF = True
        app.logger.warning(
            "X-Forwarded-For header received while ELI_TRUST_PROXY!=1; "
            "using remote_addr for rate limiting. Set ELI_TRUST_PROXY=1 behind a trusted proxy."
        )
    now = time.time()
    ip = request.remote_addr or "unknown"
    login_key = "login:" + name
    ip_key = "ip:" + ip
    with g.db:
        g.db.execute("delete from attempts where at<?", (now - ATTEMPT_WINDOW_LOGIN,))
    row = g.db.execute("select * from accounts where login=?", (name,)).fetchone()
    same_authenticated_user = bool(row and g.user and g.user == row["id"])
    if (
        (
            not same_authenticated_user
            and g.db.execute(
                "select count(*) from attempts where key=? and at>=?",
                (login_key, now - ATTEMPT_WINDOW_LOGIN),
            ).fetchone()[0]
            >= ATTEMPT_LIMIT_LOGIN
        )
        or g.db.execute(
            "select count(*) from attempts where key=? and at>=?",
            (ip_key, now - ATTEMPT_WINDOW_IP),
        ).fetchone()[0]
        >= ATTEMPT_LIMIT_IP
        or g.db.execute(
            "select count(*) from attempts where key like 'ip:%' and at>=?",
            (now - ATTEMPT_WINDOW_GLOBAL,),
        ).fetchone()[0]
        >= ATTEMPT_LIMIT_GLOBAL
    ):
        abort(429)
    if row:
        if not check_password_hash(row["password"], pw):
            _record_failed_attempt(login_key, ip_key, now)
            abort(403)
        user = row["id"]
        token = secrets.token_urlsafe(32)
        with g.db:
            if g.user and g.token:
                g.db.execute("delete from devices where token=?", (g.token,))
            g.db.execute("delete from attempts where key=?", (login_key,))
            g.db.execute("delete from devices where expires<=?", (now,))
            g.db.execute(
                "insert into devices values(?,?,?,?)",
                (
                    digest(token),
                    user,
                    f.get("label", "Browser")[:48],
                    int(now + 604800),
                ),
            )
    else:
        check_password_hash(_DUMMY_HASH, pw)
        key = f.get("invite", "")
        secret = os.getenv("ELI_REGISTRATION", "")
        key_digest = digest(key)
        secret_ok = bool(
            secret and secrets.compare_digest(secret.encode(), key.encode())
        )
        inv = g.db.execute(
            "select team from invites where token=? and expires>?",
            (key_digest, now),
        ).fetchone()
        if not inv and not secret_ok:
            _record_failed_attempt(login_key, ip_key, now)
            abort(403)
        pw_hash = generate_password_hash(pw)
        token = secrets.token_urlsafe(32)
        try:
            with g.db:
                g.db.execute("begin immediate")
                if g.db.execute(
                    "select 1 from accounts where login=?", (name,)
                ).fetchone():
                    raise sqlite3.IntegrityError("duplicate login")
                inv = g.db.execute(
                    "select team from invites where token=? and expires>?",
                    (key_digest, now),
                ).fetchone()
                if not inv and not secret_ok:
                    raise PermissionError("invite unavailable")
                user = uid()
                team_id = inv[0] if inv else uid()
                g.db.execute(
                    "insert into accounts values(?,?,?)",
                    (user, name, pw_hash),
                )
                if inv:
                    g.db.execute("delete from invites where token=?", (key_digest,))
                else:
                    g.db.execute(
                        "insert into teams(id,title,owner) values(?,?,?)",
                        (team_id, name + " Studio", user),
                    )
                g.db.execute("insert into members values(?,?)", (team_id, user))
                if g.user and g.token:
                    g.db.execute("delete from devices where token=?", (g.token,))
                g.db.execute("delete from attempts where key=?", (login_key,))
                g.db.execute("delete from devices where expires<=?", (now,))
                g.db.execute(
                    "insert into devices values(?,?,?,?)",
                    (
                        digest(token),
                        user,
                        f.get("label", "Browser")[:48],
                        int(now + 604800),
                    ),
                )
        except (sqlite3.IntegrityError, PermissionError):
            _record_failed_attempt(login_key, ip_key, now)
            abort(403)
    res = redirect("/")
    res.set_cookie(
        _cookie_name(),
        token,
        httponly=True,
        secure=origin.startswith("https:"),
        samesite="Strict",
        path="/",
        max_age=604800,
    )
    return res


def team(t, owner=False):
    row = g.db.execute(
        "select teams.* from teams join members on members.team=teams.id where teams.id=? and user=?",
        (t, g.user),
    ).fetchone()
    if not row or (owner and row["owner"] != g.user):
        abort(403)
    return row


@app.get("/")
def home():
    return render_template_string(
        Path(__file__).with_name("dashboard.html").read_text(),
        user=g.user,
        teams=g.db.execute(
            "select teams.* from teams join members on teams.id=members.team where user=?",
            (g.user,),
        ).fetchall(),
        devices=g.db.execute(
            "select * from devices where user=? and expires>?", (g.user, time.time())
        ),
        billing=bool(_billing_config()),
        root=root,
    )


@app.post("/revoke")
def revoke():
    revoke_all = request.form.get("all") in ("1", "true")
    target = request.form.get("token", g.token)
    with g.db:
        if revoke_all:
            g.db.execute("delete from devices where user=?", (g.user,))
        else:
            g.db.execute(
                "delete from devices where token=? and user=?",
                (target, g.user),
            )
    res = redirect("/")
    if revoke_all or target == g.token:
        res.delete_cookie(_cookie_name(), path="/")
        if origin.startswith("https:"):
            res.delete_cookie("eli", path="/")
    return res


@app.post("/password")
def change_password():
    f = request.form
    current_pw = f.get("current_password", "")
    new_pw = f.get("new_password", "")
    if not current_pw or not 12 <= len(new_pw) <= 200:
        abort(400)
    row = g.db.execute(
        "select id, password from accounts where id=?", (g.user,)
    ).fetchone()
    if not row or not check_password_hash(row["password"], current_pw):
        abort(403)
    new_hash = generate_password_hash(new_pw)
    now = time.time()
    token = secrets.token_urlsafe(32)
    with g.db:
        g.db.execute("update accounts set password=? where id=?", (new_hash, g.user))
        g.db.execute("delete from devices where user=?", (g.user,))
        g.db.execute(
            "insert into devices values(?,?,?,?)",
            (
                digest(token),
                g.user,
                f.get("label", "Browser")[:48],
                int(now + 604800),
            ),
        )
    res = redirect("/")
    res.set_cookie(
        _cookie_name(),
        token,
        httponly=True,
        secure=origin.startswith("https:"),
        samesite="Strict",
        path="/",
        max_age=604800,
    )
    return res


@app.post("/invite/<t>")
def invite(t):
    g.error_context = {"team": t}
    team(t, True)
    key = secrets.token_urlsafe(24)
    with g.db:
        g.db.execute(
            "insert into invites values(?,?,?)", (digest(key), t, time.time() + 86400)
        )
    return render_template_string(
        '<p>Single-use registration code valid for 24 hours</p><code>{{key}}</code><p><a href="/">Back</a></p>',
        key=key,
    )


@app.get("/studio/<t>/assets/<path:asset>")
def asset(t, asset):
    from flask import send_from_directory

    g.error_context = {"team": t}
    row = team(t)
    if not _ASSET_ALLOWLIST.fullmatch(asset):
        abort(404)
    if asset == "plugins/studio.json" and row["plan"] != "Studio":
        res = make_response(
            jsonify({"error": "Studio plugins require a Studio plan", "upgrade": True}),
            403,
        )
        res.headers["Cache-Control"] = "private, no-store"
        return res
    mime = {
        ".js": "text/javascript",
        ".json": "application/json",
        ".bin": "application/octet-stream",
        ".webp": "image/webp",
        ".txt": "text/plain",
    }.get(Path(asset).suffix)
    return send_from_directory(_ASSETS_DIR, asset, mimetype=mime)


@app.get("/studio/<t>/<name>")
def studio(t, name):
    g.error_context = {"team": t, "project": name}
    membership = team(t)
    _safe_project_folder(t, name)
    html = Path(__file__).with_name("ELI.html").read_text()
    script = """const teamPath=location.pathname;projectName=decodeURIComponent(teamPath.split('/').pop());
 async function cloudLoad(){try{init();let res=await fetch(teamPath+'/load');if(!res.ok)throw Error('Could not open beat');let d=await res.json();if(d.revision){await openProject(d);revision=d.revision}say('Team revision '+revision)}catch(e){say(e.message)}}
 save=async function(){try{init();let res=await fetch(teamPath+'/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({state:snapshot(),expected:revision})});if(!res.ok)throw Error(await res.text());revision=(await res.json()).revision;say('Saved team revision '+revision)}catch(e){say(e.message)}};
 recallBrowser=cloudLoad;document.querySelector('header').insertAdjacentHTML('beforeend','<button onclick="cloudLoad()">Load team</button><a href="/">Teams</a>');say('Load team before editing an existing beat');"""
    script += "allow64=" + ("true" if membership["plan"] == "Studio" else "false") + ";"
    return (
        html.replace("Save in browser", "Save team")
        .replace("Browser storage is device-specific.", "Team audio is shared.")
        .replace(
            'btn("Beat • "+projectName,"disk(\'name\')")',
            'btn("Beat • "+projectName,"cloudLoad()")',
        )
        .replace("</script></html>", script + "</script></html>")
    )


@app.route("/studio/<t>/<name>/<op>", methods=["POST", "GET"])
def project(t, name, op):
    g.error_context = {"team": t, "project": name}
    row = team(t)
    team_dir, folder = _safe_project_folder(t, name)
    if op == "load" and request.method == "GET":
        if not (team_dir / "ledger.sqlite").exists() or not (
            folder / "project.json"
        ).exists():
            return dict(revision=0)
        rev = revision(folder)
        g.error_context["revision"] = rev
        if not rev:
            return dict(revision=0)
        try:
            return dict(load(folder, "load"), revision=rev)
        except (
            KeyError,
            ValueError,
            IndexError,
            TypeError,
            json.JSONDecodeError,
            OSError,
        ):
            return _error_response(
                "Could not load beat", 500, team=t, project=name, revision=rev
            )
    if op != "save" or request.method != "POST":
        abort(405)
    d = request.get_json(silent=True)
    if not isinstance(d, dict):
        return _error_response("Invalid beat", 400, team=t, project=name)
    state = d.get("state")
    if not isinstance(state, dict) or not isinstance(state.get("banks"), list):
        return _error_response("Invalid beat", 400, team=t, project=name)
    mixer = state.get("mixer", {})
    if mixer is None:
        mixer = {}
    if not isinstance(mixer, dict):
        return _error_response("Invalid beat", 400, team=t, project=name)
    limit = mixer.get("limit", 16)
    if isinstance(limit, bool) or not isinstance(limit, (int, float)):
        return _error_response("Invalid beat", 400, team=t, project=name)
    expected = d.get("expected")
    if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
        return _error_response("Invalid beat", 400, team=t, project=name)
    if row["plan"] != "Studio" and (len(state["banks"]) > 16 or limit > 16):
        return _error_response("Studio plan required", 403, team=t, project=name)
    quota = _env_int("ELI_TEAM_QUOTA_BYTES", DEFAULT_TEAM_QUOTA_BYTES, minimum=1)
    used_bytes = _team_storage_bytes(team_dir)
    incoming_bytes = request.content_length
    if incoming_bytes is None:
        incoming_bytes = len(request.get_data())
    if used_bytes + incoming_bytes > quota:
        return _error_response(
            "Team storage quota exceeded",
            413,
            team=t,
            project=name,
            used_bytes=used_bytes,
            quota_bytes=quota,
        )
    max_concurrent = _env_int(
        "ELI_TEAM_MAX_CONCURRENT", DEFAULT_TEAM_MAX_CONCURRENT, minimum=1
    )
    max_queued = _env_int("ELI_TEAM_MAX_QUEUED", DEFAULT_TEAM_MAX_QUEUED, minimum=0)
    max_global = _env_int(
        "ELI_GLOBAL_MAX_INFLIGHT", DEFAULT_GLOBAL_MAX_INFLIGHT, minimum=1
    )
    queue_timeout = _env_int(
        "ELI_TEAM_QUEUE_TIMEOUT", DEFAULT_TEAM_QUEUE_TIMEOUT, minimum=1
    )
    slot = _team_limiter.acquire(
        t, max_concurrent, max_queued, queue_timeout, max_global=max_global
    )
    if slot != "acquired":
        msg = (
            "Team compute queue timed out"
            if slot == "timeout"
            else "Team concurrency limit reached"
        )
        return _error_response(
            msg,
            429,
            team=t,
            project=name,
            max_concurrent=max_concurrent,
            max_queued=max_queued,
        )
    created_folder = False
    try:
        if not folder.exists():
            with g.db:
                g.db.execute("begin immediate")
                team_dir.mkdir(parents=True, exist_ok=True)
                if not folder.exists():
                    if row["plan"] == "Community":
                        existing_projects = [
                            p
                            for p in team_dir.iterdir()
                            if p.is_dir() and p.name != "Library"
                        ]
                        if len(existing_projects) >= 5:
                            return _error_response(
                                "Community workspace limit reached",
                                409,
                                team=t,
                                project=name,
                            )
                    folder.mkdir(parents=True, exist_ok=True)
                    created_folder = True
        try:
            ref = []
            rev, h = transition(
                folder,
                expected,
                "user-" + g.user,
                lambda: ref.append(prepare(folder, state)) or ref[0],
            )
            publish(folder, ref[0])
            return dict(revision=rev)
        except (KeyError, ValueError, IndexError, TypeError):
            if created_folder and not (folder / "project.json").exists():
                shutil.rmtree(folder, ignore_errors=True)
            current_rev = (
                revision(folder) if (team_dir / "ledger.sqlite").exists() else 0
            )
            return _error_response(
                "Invalid or stale beat. Export a portable copy before reloading.",
                409,
                team=t,
                project=name,
                revision=current_rev,
            )
    finally:
        _team_limiter.release(t)


@app.post("/billing/<t>")
def billing(t):
    import stripe

    g.error_context = {"team": t}
    row = team(t, True)
    cfg = _billing_config()
    if not cfg:
        abort(503)
    api_key, price_id, _ = cfg
    stripe.api_key = api_key
    customer = row["customer"]
    if not customer:
        customer = stripe.Customer.create(
            metadata={"team": t}, idempotency_key="eli-" + t
        ).id
        with g.db:
            g.db.execute("update teams set customer=? where id=?", (customer, t))
    if row["plan"] == "Studio":
        return redirect(
            stripe.billing_portal.Session.create(
                customer=customer, return_url=origin + "/"
            ).url,
            303,
        )
    subs = stripe.Subscription.list(
        customer=customer, status="all", price=price_id
    )
    if any(
        s.status not in ("canceled", "incomplete_expired")
        for s in subs.auto_paging_iter()
    ):
        return redirect(
            stripe.billing_portal.Session.create(
                customer=customer, return_url=origin + "/"
            ).url,
            303,
        )
    return redirect(
        stripe.checkout.Session.create(
            mode="subscription",
            customer=customer,
            client_reference_id=t,
            line_items=[{"price": price_id, "quantity": 1}],
            success_url=origin + "/",
            cancel_url=origin + "/",
            idempotency_key="eli-checkout-" + t + "-" + str(int(time.time() // 600)),
        ).url,
        303,
    )


@app.post("/webhook")
def webhook():
    import stripe

    cfg = _billing_config()
    if not cfg:
        abort(503)
    if len(request.data) > WEBHOOK_BODY_LIMIT:
        abort(413)
    api_key, price_id, webhook_secret = cfg
    stripe.api_key = api_key
    try:
        event = stripe.Webhook.construct_event(
            request.data,
            request.headers.get("Stripe-Signature", ""),
            webhook_secret,
        )
    except Exception:
        abort(400)
    if event.type.startswith("customer.subscription."):
        customer = event.data.object.customer
        subs = stripe.Subscription.list(
            customer=customer, price=price_id, status="all"
        )
        active = any(
            s.status in ("active", "trialing") for s in subs.auto_paging_iter()
        )
        with g.db:
            g.db.execute(
                "update teams set plan=? where customer=?",
                ("Studio" if active else "Community", customer),
            )
    return "", 204


if __name__ == "__main__":
    import sys
    from core.startup import run

    raise SystemExit(
        run(sys.argv[1:], default_mode="hosted", hosted_module=sys.modules[__name__])
    )
