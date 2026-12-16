"""Optional invitation-only team service, isolated from desktop media and credentials."""

import os, time, sqlite3, secrets, re, hashlib, json
from pathlib import Path
from flask import (
    Flask,
    g,
    request,
    abort,
    redirect,
    render_template_string,
    make_response,
)
from werkzeug.security import generate_password_hash, check_password_hash
from core.disk_store import save, load
from eli_saas_core import transition, revision

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 80 * 1024**2
root = Path(os.getenv("ELI_TEAM_HOME", str(Path.home() / "ELITeams")))
root.mkdir(parents=True, exist_ok=True)
origin = os.getenv("ELI_TEAM_ORIGIN", "http://127.0.0.1:8754")


def conn():
    db = sqlite3.connect(root / "team.db", timeout=15)
    db.row_factory = sqlite3.Row
    return db


with conn() as db:
    db.executescript("""
 CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY, login TEXT UNIQUE, password TEXT);
 CREATE TABLE IF NOT EXISTS teams(id TEXT PRIMARY KEY,title TEXT,owner TEXT,customer TEXT UNIQUE,plan TEXT DEFAULT 'Community');
 CREATE TABLE IF NOT EXISTS members(team TEXT,user TEXT,PRIMARY KEY(team,user));
 CREATE TABLE IF NOT EXISTS devices(token TEXT PRIMARY KEY,user TEXT,label TEXT,expires INTEGER);
 CREATE TABLE IF NOT EXISTS invites(token TEXT PRIMARY KEY,team TEXT,expires INTEGER);
 CREATE TABLE IF NOT EXISTS attempts(at INTEGER);
 """)


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def uid():
    return secrets.token_hex(16)


@app.before_request
def gate():
    if (
        request.method == "POST"
        and request.path != "/webhook"
        and request.headers.get("Origin") != origin
    ):
        abort(403)
    g.db = conn()
    g.token = digest(request.cookies.get("eli", ""))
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
    res.headers["Cache-Control"] = "no-store"
    res.headers["X-Frame-Options"] = "DENY"
    res.headers["X-Content-Type-Options"] = "nosniff"
    return res


@app.post("/login")
def login():
    f = request.form
    name = f["login"].lower()
    pw = f["password"]
    if not re.fullmatch("[a-z0-9_-]{3,40}", name) or not 12 <= len(pw) <= 200:
        abort(400)
    with g.db:
        g.db.execute("delete from attempts where at<?", (time.time() - 60,))
        if g.db.execute("select count(*) from attempts").fetchone()[0] >= 50:
            abort(429)
        g.db.execute("insert into attempts values(?)", (time.time(),))
    with g.db:
        g.db.execute("begin immediate")
        row = g.db.execute("select * from accounts where login=?", (name,)).fetchone()
        if row:
            if not check_password_hash(row["password"], pw):
                abort(403)
            user = row["id"]
        else:
            key = f.get("invite", "")
            secret = os.getenv("ELI_REGISTRATION", "")
            inv = g.db.execute(
                "select team from invites where token=? and expires>?",
                (digest(key), time.time()),
            ).fetchone()
            if not inv and not (
                secret and secrets.compare_digest(secret.encode(), key.encode())
            ):
                abort(403)
            user = uid()
            team = inv[0] if inv else uid()
            g.db.execute(
                "insert into accounts values(?,?,?)",
                (user, name, generate_password_hash(pw)),
            )
            if inv:
                g.db.execute("delete from invites where token=?", (digest(key),))
            else:
                g.db.execute(
                    "insert into teams(id,title,owner) values(?,?,?)",
                    (team, name + " Studio", user),
                )
            g.db.execute("insert into members values(?,?)", (team, user))
        token = secrets.token_urlsafe(32)
        g.db.execute(
            "insert into devices values(?,?,?,?)",
            (
                digest(token),
                user,
                f.get("label", "Browser")[:48],
                int(time.time() + 604800),
            ),
        )
    res = redirect("/")
    res.set_cookie(
        "eli",
        token,
        httponly=True,
        secure=origin.startswith("https:"),
        samesite="Strict",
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
        billing=bool(os.getenv("ELI_STRIPE_PRICE")),
        root=root,
    )


@app.post("/revoke")
def revoke():
    with g.db:
        g.db.execute(
            "delete from devices where token=? and user=?",
            (request.form.get("token", g.token), g.user),
        )
    return redirect("/")


@app.post("/invite/<t>")
def invite(t):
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


@app.get("/studio/<t>/assets/<asset>")
def asset(t,asset):
    from flask import send_from_directory
    team(t)
    return send_from_directory(Path(__file__).parent/"assets",asset)

@app.get("/studio/<t>/<name>")
def studio(t, name):
    membership=team(t)
    if not re.fullmatch("[A-Za-z0-9 _-]{1,60}", name) or not name.strip():
        abort(400)
    html = Path(__file__).with_name("ELI.html").read_text()
    script = """const teamPath=location.pathname;projectName=decodeURIComponent(teamPath.split('/').pop());
 async function cloudLoad(){try{init();let res=await fetch(teamPath+'/load');if(!res.ok)throw Error('Could not open beat');let d=await res.json();if(d.revision){await openProject(d);revision=d.revision}say('Team revision '+revision)}catch(e){say(e.message)}}
 save=async function(){try{init();let res=await fetch(teamPath+'/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({state:snapshot(),expected:revision})});if(!res.ok)throw Error(await res.text());revision=(await res.json()).revision;say('Saved team revision '+revision)}catch(e){say(e.message)}};
 recallBrowser=cloudLoad;document.querySelector('header').insertAdjacentHTML('beforeend','<button onclick="cloudLoad()">Load team</button><a href="/">Teams</a>');say('Load team before editing an existing beat');"""
    script+="allow64="+("true" if membership["plan"]=="Studio" else "false")+";"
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
    row = team(t)
    if not re.fullmatch("[A-Za-z0-9 _-]{1,60}", name) or not name.strip():
        abort(400)
    folder = root / t / name
    folder.parent.mkdir(exist_ok=True)
    if op == "load" and request.method == "GET":
        with g.db:
            g.db.execute("begin immediate")
            rev = revision(folder)
            return dict(load(folder, "load"), revision=rev) if rev else dict(revision=0)
    if op != "save" or request.method != "POST":
        abort(405)
    d = request.get_json()
    if row["plan"]!="Studio" and (len(d["state"]["banks"])>16 or d["state"].get("mixer",{}).get("limit",16)>16):
        return "Studio plan required",403
    try:
        with g.db:
            g.db.execute("begin immediate")
            if (
                not folder.exists()
                and row["plan"] == "Community"
                and len(list((root / t).glob("*/project.json"))) >= 5
            ):
                return "Community workspace limit reached", 409
            rev, h = transition(
                folder,
                d["expected"],
                "user-" + g.user,
                lambda: save(folder, d["state"]),
            )
        return dict(revision=rev)
    except (KeyError, ValueError, IndexError, TypeError):
        return "Invalid or stale beat. Export a portable copy before reloading.", 409


@app.post("/billing/<t>")
def billing(t):
    import stripe

    row = team(t, True)
    stripe.api_key = os.environ["ELI_STRIPE_KEY"]
    if not os.environ.get("ELI_STRIPE_WEBHOOK"):
        abort(503)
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
    return redirect(
        stripe.checkout.Session.create(
            mode="subscription",
            customer=customer,
            line_items=[{"price": os.environ["ELI_STRIPE_PRICE"], "quantity": 1}],
            success_url=origin + "/",
            cancel_url=origin + "/",
        ).url,
        303,
    )


@app.post("/webhook")
def webhook():
    import stripe

    stripe.api_key = os.environ["ELI_STRIPE_KEY"]
    try:
        event = stripe.Webhook.construct_event(
            request.data,
            request.headers.get("Stripe-Signature", ""),
            os.environ["ELI_STRIPE_WEBHOOK"],
        )
    except Exception:
        abort(400)
    if event.type.startswith("customer.subscription."):
        customer = event.data.object.customer
        subs = stripe.Subscription.list(
            customer=customer, price=os.environ["ELI_STRIPE_PRICE"], status="all"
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
