import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
import time
from tempfile import TemporaryDirectory
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from flask import Flask, Response, abort, flash, g, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.wsgi import ClosingIterator

from .backups import NOTICE_DAYS, expiring_history, safe_name, save_clan_history, save_full_database
from . import wa_group_management, account_security, ai_routing, card_catalog, clan_ai, discord_oauth, missions, participation_rules, player_verification, reports, rewards, suggestions, turnstile, web_profiles
from .card_catalog import IMAGE_ORIGIN
from .decks import add_podium_decks, game_deck_url, shared_deck
from .whatsapp import reply as whatsapp_reply
from .whatsapp_context import RecentChats
from .platforms import (COMMANDS, discord, discord_interaction, discord_invite, link_clan, private_text_channel,
                        registered_clan, telegram)
from .rankings import (clan_overview as overview_data, METRICS, OVERVIEW_DAILY, PARTICIPATION_METRICS, PARTICIPATION_NOTE, PERIODIC, ROLES, TZ, command_reply,
                       get_ranking, midnight, oldest_day, participation_days, period_start, tag)
from .store import Store
from . import tournament_web, clan_trends
from .change_history import RELEASE_HISTORY

SETTING_FIELDS = {
    "public_url": "URL pública HTTPS",
    "royale_key": "Clave de Clash Royale",
    "royale_rate": "Límite global de consultas por segundo",
    "discord_app": "ID de aplicación Discord",
    "discord_key": "Clave pública Discord",
    "discord_token": "Token del bot Discord",
    suggestions.DISCORD_CHANNEL: "ID del canal de Discord para sugerencias de ClashBot",
    "project_discord": "Invitación al Discord del proyecto",
    "discord_oauth_secret": "Client Secret de OAuth2 de Discord",
    "telegram_token": "Token del bot Telegram",
}
SECRET_FIELDS = {"royale_key", "discord_token", "discord_oauth_secret", "telegram_token"}
EXTERNAL = {"bridge_manage_group", "discord_hook", "telegram_hook", "bridge_desired", "bridge_status", "bridge_command", "bridge_missions", "bridge_reports", "bridge_suggestions"}
LOGIN = re.compile(r"[a-z0-9_.-]{3,40}")
MIGRATION_NOTICE = "Ya no pertenecés a ese clan. Por favor, ingresá el tag de tu nuevo clan."

def database_download(filename, build):
    temporary = TemporaryDirectory(prefix="royale-backup-")
    path = os.path.join(temporary.name, "backup.sqlite3")
    handle = None
    try:
        build(path)
        handle = open(path, "rb")
        response = send_file(handle, download_name=filename, mimetype="application/vnd.sqlite3",
                             as_attachment=True, conditional=False, etag=False)
        response.content_length = os.fstat(handle.fileno()).st_size
        response.response = ClosingIterator(response.response, [handle.close, temporary.cleanup])
        return response
    except BaseException:
        if handle is not None:
            handle.close()
        temporary.cleanup()
        raise


def create_app(config=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.getenv("APP_SECRET"),
        DATABASE=os.getenv("DATABASE_PATH", "data/royale.sqlite3"),
        BRIDGE_KEY=os.getenv("BRIDGE_KEY", ""),
        TURNSTILE_DISABLED=os.getenv("TURNSTILE_DISABLED", "0") == "1",
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "1") != "0",
        MAX_CONTENT_LENGTH=256 * 1024,
        PERMANENT_SESSION_LIFETIME=12 * 3600,
    )
    if config:
        app.config.update(config)
    if not app.secret_key or len(app.secret_key) < 32:
        raise RuntimeError("Definí APP_SECRET con al menos 32 caracteres.")
    store = Store(app.config["DATABASE"], app.secret_key)
    whatsapp_chats = RecentChats()
    app.extensions["royale"] = store
    tg_secret = hmac.new(app.secret_key.encode(), b"telegram-webhook", "sha256").hexdigest()
    admin = os.getenv("BOOTSTRAP_ADMIN", "admin").strip().lower()
    password = os.getenv("BOOTSTRAP_PASSWORD", "")
    with store.db(write=True) as db:
        if not db.execute("SELECT 1 FROM users WHERE super=1").fetchone():
            if not LOGIN.fullmatch(admin) or len(password) < 12:
                raise RuntimeError("Para el primer inicio, definí BOOTSTRAP_ADMIN y BOOTSTRAP_PASSWORD (12 caracteres o más).")
            db.execute("INSERT INTO users(login,password,super) VALUES (?,?,1)", (admin, generate_password_hash(password)))
    dummy_password = generate_password_hash(secrets.token_urlsafe(24))

    @app.before_request
    def load_user():
        g.user = None
        g.profile = None
        g.active_clan = None
        g.clan_permissions = {}
        g.clan_role = None
        if request.endpoint in EXTERNAL or request.endpoint in {"static", "ready", "deck_share_asset", "public_tournament"}:
            return
        if session.get("uid"):
            with store.db() as db:
                live = db.execute("SELECT 1 FROM browser_sessions WHERE id=? AND user_id=? AND touched>?",
                                  (session.get("browser"), session["uid"], int(time.time()) - account_security.IDLE_SECONDS)).fetchone()
            if not live:
                session.clear()
                if request.method == "POST":
                    abort(401)
        if session.get("uid"):
            with store.db() as db:
                g.user = db.execute("SELECT * FROM users WHERE id=? AND version=?",
                                    (session["uid"], session.get("version"))).fetchone()
                if g.user:
                    g.profile = web_profiles.context(db, g.user)
        if request.method == "POST":
            submitted = request.form.get("csrf", "")
            expected = session.get("csrf")
            if not expected or not submitted.isascii() or not hmac.compare_digest(expected, submitted):
                abort(403)
        public = ("index", "register", "deck_proof", "recover", "discord_login", "discord_callback", "deck_share", None)
        if g.user is None:
            if request.endpoint not in public:
                return redirect(url_for("index"))
            return
        if g.profile and g.profile["blocked"]:
            session.clear()
            return render_login("El acceso de esta cuenta está suspendido. Contactá a la administración."), 403
        if not g.user["super"] and (not g.profile["clan"] or session.get("membership") in {"migrate", "retry"}):
            if request.endpoint not in {"account", "web_migration", "logout", "session_activity", "deck_proof", "discord_link_account", "discord_callback", "deck_share", None}:
                return redirect(url_for("account", _anchor="migracion"))
            return
        with store.db() as db:
            target = (g.profile or {}).get("clan")
            if target and not g.user["super"] and g.profile["player"]:
                removed = db.execute("""SELECT 1 FROM clans c LEFT JOIN members m ON m.clan=c.tag AND m.tag=?
                    WHERE c.tag=? AND COALESCE(m.present,0)=0 AND c.updated>?""",
                    (g.profile["player"], target, session.get("membership_checked", 0))).fetchone()
                if removed:
                    session["membership"] = "migrate"
                    if request.endpoint not in {"account", "web_migration", "logout", "session_activity"}:
                        return redirect(url_for("account", _anchor="migracion"))
                    return

            if g.user["super"]:
                target = (request.view_args or {}).get("clan") or session.get("active_clan") or target
                if not target:
                    first = db.execute("SELECT tag FROM clans ORDER BY name,tag LIMIT 1").fetchone()
                    target = first["tag"] if first else None
            if target:
                g.active_clan = db.execute("SELECT tag,name FROM clans WHERE tag=?", (target,)).fetchone()
            if g.active_clan:
                access = db.execute("SELECT role FROM access WHERE clan=? AND user_id=?", (target, g.user["id"])).fetchone()
                g.clan_role = access["role"] if access else None
                g.clan_permissions = web_profiles.permissions(db, target, g.user["id"], g.clan_role, g.user["super"])
                if not g.clan_role and db.execute("SELECT 1 FROM web_veterans WHERE clan=? AND user_id=?",
                                                  (target, g.user["id"])).fetchone():
                    g.clan_role = "veterano"

    @app.after_request
    def headers(response):
        captcha_action = getattr(g, "turnstile", None)
        captcha_policy = (f"; script-src 'self' {turnstile.ORIGIN}; frame-src {turnstile.ORIGIN}"
                          if captcha_action else "")
        response.headers.update({
            "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": f"default-src 'self'; img-src 'self' data: {IMAGE_ORIGIN}; frame-ancestors 'none'; form-action 'self'; base-uri 'self'{captcha_policy}",
            "Cache-Control": "no-store",
        })
        return response

    @app.context_processor
    def globals_for_templates():
        return {"csrf": session.setdefault("csrf", secrets.token_urlsafe(32))}

    def can_access(clan, leader=False, permission=None):
        if g.user is None:
            abort(401)
        if not g.user["super"] and (not g.active_clan or g.active_clan["tag"] != clan):
            abort(404)
        with store.db() as db:
            row = db.execute("""SELECT c.*,a.role FROM clans c LEFT JOIN access a
                ON a.clan=c.tag AND a.user_id=? WHERE c.tag=?""", (g.user["id"], clan)).fetchone()
            if not row or (leader and not (g.user["super"] or row["role"] == "lider")):
                abort(404)
            perms = web_profiles.permissions(db, clan, g.user["id"], row["role"], g.user["super"])
            if permission and not perms.get(permission):
                abort(404)
        if g.user["super"]:
            session["active_clan"] = clan
        return dict(row, permissions=perms)

    def require_super():
        if not g.user or not g.user["super"]:
            abort(403)

    def audit(db, action, clan=None):
        actor_role = "super" if g.user["super"] else g.clan_role or "jugador"
        db.execute("INSERT INTO audit(at,actor,clan,action,actor_role) VALUES (?,?,?,?,?)",
                   (int(time.time()), g.user["login"], clan, action, actor_role))

    tournament_web.register(app, store, can_access, audit)

    def set_user_session(user_id, version):
        session.clear()
        session.permanent = True
        browser = secrets.token_urlsafe(24)
        now = int(time.time())
        with store.db(write=True) as db:
            db.execute("DELETE FROM browser_sessions WHERE touched<=?", (now - account_security.IDLE_SECONDS,))
            db.execute("INSERT INTO browser_sessions VALUES (?,?,?)", (browser, user_id, now))
        session.update(uid=user_id, version=version, browser=browser, csrf=secrets.token_urlsafe(32),
                       membership_checked=now)

    @app.post("/sesion/actividad")
    def session_activity():
        if not g.user:
            abort(401)
        now = int(time.time())
        with store.db(write=True) as db:
            result = db.execute("UPDATE browser_sessions SET touched=? WHERE id=? AND user_id=? AND touched>?",
                                (now, session["browser"], g.user["id"], now-account_security.IDLE_SECONDS))
        return ("", 204) if result.rowcount else ("", 401)


    def start_verified_session(user):
        with store.db() as db:
            profile = web_profiles.context(db, user)
        if profile and profile["blocked"]:
            return render_login("El acceso de esta cuenta está suspendido. Contactá a la administración."), 403
        set_user_session(user["id"], user["version"])
        if user["super"]:
            return redirect(url_for("index"))
        if profile["player"] and profile["clan"]:
            try:
                actual = player_verification.player_profile(store, profile["player"])
            except ValueError:
                session["membership"] = "retry"
                flash("No pudimos comprobar la pertenencia en Clash Royale. Volvé a intentar desde Mi cuenta.")
                return redirect(url_for("account", _anchor="migracion"))
            if (actual.get("clan") or {}).get("tag") != profile["clan"]:
                session["membership"] = "migrate"
                return redirect(url_for("account", _anchor="migracion"))
        if not profile["player"]:
            session["membership"] = "retry"
            return redirect(url_for("account", _anchor="migracion"))
        return redirect(url_for("index" if profile["clan"] else "account"))

    def profile_for_clan(player, clan):
        profile = player_verification.player_profile(store, player)
        clan_data = profile.get("clan") or {}
        if clan_data.get("tag") != clan:
            raise ValueError("Ese jugador no figura en el clan indicado. Revisá los tags.")
        return str(clan_data.get("name") or clan)[:80]

    def ensure_clan(db, clan, name):
        db.execute("INSERT OR IGNORE INTO clans(tag,name,added) VALUES (?,?,?)", (clan, name, int(time.time())))

    @app.get("/ready")
    def ready():
        with store.db() as db:
            db.execute("SELECT 1")
        return {"status": "ready"}

    def invite_urls(cfg, telegram_code="lobby"):
        app_id = cfg.get("discord_app", "")
        username = cfg.get("telegram_name", "")
        return {
            "discord": discord_invite(app_id) if re.fullmatch(r"\d{16,22}", app_id) else None,
            "telegram": f"https://t.me/{username}?startgroup={telegram_code}" if re.fullmatch(r"[A-Za-z0-9_]{5,32}", username) else None,
        }

    def turnstile_required(cfg, action):
        return not app.config["TURNSTILE_DISABLED"] and turnstile.required(cfg, action)

    def render_auth(template, action, cfg, **context):
        captcha = ({"key": cfg.get("turnstile_site_key", ""), "action": action}
                   if action and turnstile_required(cfg, action) else None)
        g.turnstile = action if captcha else None
        return render_template(template, captcha=captcha, **context)

    def check_turnstile(cfg, action):
        if turnstile_required(cfg, action):
            return turnstile.validate(store, cfg, request.form.get(turnstile.TOKEN_FIELD, ""), action)
        return None

    def render_login(error=None, cfg=None):
        if cfg is None:
            cfg = store.get_settings()
        return render_auth("login.html", "login", cfg, error=error, invites=invite_urls(cfg),
                           discord_login_available=discord_oauth.configured(cfg), project_discord=cfg.get("project_discord"))

    @app.route("/", methods=["GET", "POST"])
    def index():
        if request.method == "POST":
            login = request.form.get("login", "").strip().lower()[:64]
            supplied = request.form.get("password", "")[:200]
            now = int(time.time())
            ip = request.remote_addr or "unknown"
            scope = hashlib.sha256(f"{ip}:{login}".encode()).hexdigest()
            ip_scope = hashlib.sha256(ip.encode()).hexdigest()
            limits = [(scope, 8), (ip_scope, 40)]
            with store.db(write=True) as db:
                for key, maximum in limits:
                    row = db.execute("SELECT count,expires FROM login_limits WHERE scope=?", (key,)).fetchone()
                    if row and row["expires"] > now and row["count"] >= maximum:
                        return render_login("Demasiados intentos. Volvé a probar en 15 minutos."), 429
                for key, _ in limits:
                    db.execute("INSERT INTO login_limits VALUES (?,1,?) ON CONFLICT(scope) DO UPDATE SET "
                               "count=CASE WHEN expires<=? THEN 1 ELSE count+1 END, "
                               "expires=CASE WHEN expires<=? THEN excluded.expires ELSE expires END",
                               (key, now + 900, now, now))
                user = db.execute("SELECT * FROM users WHERE login=?", (login,)).fetchone()
            cfg = store.get_settings()
            if challenge := check_turnstile(cfg, "login"):
                error, status = challenge
                return render_login(error, cfg), status
            valid = check_password_hash(user["password"] if user else dummy_password, supplied)
            if not user or not valid:
                return render_login("Usuario o contraseña incorrectos."), 401
            with store.db(write=True) as db:
                db.execute("DELETE FROM login_limits WHERE scope=?", (scope,))
            return start_verified_session(user)
        if not g.user:
            return render_login()
        community = {}
        with store.db() as db:
            key = g.active_clan["tag"] if g.active_clan else None
            publications = rewards.recent_publications(db, key) if key else []
            if key:
                links = db.execute("SELECT discord,telegram FROM web_community WHERE clan=?", (key,)).fetchone()
                community = dict(links) if links else {}
                whatsapp = db.execute("""SELECT w.url FROM wa_invites w JOIN clans c
                    ON c.tag=w.clan AND c.wa_group=w.group_id WHERE c.tag=?""", (key,)).fetchone()
                if whatsapp:
                    community["whatsapp"] = whatsapp["url"]
                indicated = db.execute("""SELECT day,template FROM mission_delegations WHERE clan=? AND day>=?
                    ORDER BY day LIMIT 7""", (key, datetime.now(TZ).date().isoformat())).fetchall() if g.clan_permissions.get("missions") else []
            else:
                indicated = []
        return render_template("lobby.html", invites=invite_urls(store.get_settings()),
                               release_history=RELEASE_HISTORY, publications=publications, community=community,
                               indicated=indicated, mission_catalog=missions.TEMPLATES)

    def registration_limited(db, scope, now, *, maximum):
        counter = db.execute("SELECT count,expires FROM login_limits WHERE scope=?", (scope,)).fetchone()
        if counter and counter["expires"] > now and counter["count"] >= maximum:
            return True
        db.execute("INSERT INTO login_limits VALUES (?,1,?) ON CONFLICT(scope) DO UPDATE SET "
                   "count=CASE WHEN expires<=? THEN 1 ELSE count+1 END, "
                   "expires=CASE WHEN expires<=? THEN excluded.expires ELSE expires END",
                   (scope, now + 900, now, now))
        return False

    @app.post("/registro/mazo")
    def deck_proof():
        if g.user and (g.user["super"] or g.profile["player"]):
            abort(403)
        now = int(time.time())
        scope = hashlib.sha256(f"deck-proof:{request.remote_addr}".encode()).hexdigest()
        with store.db(write=True) as db:
            if registration_limited(db, scope, now, maximum=45):
                return jsonify(error="Esperá unos minutos antes de volver a consultar."), 429
        try:
            clan, player = tag(request.form.get("clan", "")), tag(request.form.get("player", ""))
            with store.db() as db:
                proof = db.execute("SELECT * FROM deck_proofs WHERE id=? AND clan=? AND player=? AND expires>?",
                                   (session.get("deck_proof"), clan, player, now)).fetchone()
            profile = player_verification.player_profile(store, player)
            if (profile.get("clan") or {}).get("tag") != clan:
                raise ValueError("Ese jugador no pertenece al clan indicado.")
            with store.db(write=True) as db:
                if request.form.get("action") == "start":
                    if proof:
                        return jsonify(cards=account_security.proof_cards(db, proof), verified=False)
                    identity = account_security.create_proof(db, clan, player, profile, now)
                    session["deck_proof"] = identity
                    proof = db.execute("SELECT * FROM deck_proofs WHERE id=?", (identity,)).fetchone()
                    return jsonify(cards=account_security.proof_cards(db, proof), verified=False)
                if not proof:
                    raise ValueError("La comprobación venció. Pedí cuatro cartas nuevas.")
                verified = set(json.loads(proof["cards"])) <= account_security.deck_ids(profile)
                db.execute("UPDATE deck_proofs SET verified=? WHERE id=?", (now if verified else 0, proof["id"]))
                return jsonify(cards=account_security.proof_cards(db, proof), verified=verified)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @app.route("/registro", methods=["GET", "POST"])
    def register():
        if g.user:
            return redirect(url_for("index"))
        cfg = store.get_settings()
        with_discord = request.args.get("metodo") == "discord"
        pending = session.get("discord_registration") if with_discord else None
        now = int(time.time())
        available = discord_oauth.configured(cfg)
        if with_discord and (not available or not pending or not 0 <= now - pending["at"] <= 600):
            session.pop("discord_registration", None)
            flash("La autorización de Discord ya no está disponible. Volvé a iniciar el registro.")
            return redirect(url_for("register"))

        fields = {key: request.form.get(key, "").strip()[:64] for key in ("login", "clan", "player")}

        def registration_form(error=None):
            return render_auth("register.html", None if with_discord else "register", cfg,
                               fields=fields, error=error, with_discord=with_discord,
                               discord_login_available=available)

        if request.method == "GET":
            return registration_form()
        login = fields["login"].lower()
        password = request.form.get("password", "")
        ip = request.remote_addr or "unknown"
        scope = hashlib.sha256(f"registro:{ip}".encode()).hexdigest()
        with store.db(write=True) as db:
            if registration_limited(db, scope, now, maximum=12):
                return registration_form("Probá de nuevo en unos minutos."), 429
        if not with_discord and (challenge := check_turnstile(cfg, "register")):
            error, status = challenge
            return registration_form(error), status
        try:
            if not fields["clan"] or not fields["player"]:
                raise ValueError("Ingresá el tag del clan y el tag de tu jugador.")
            if not LOGIN.fullmatch(login):
                raise ValueError("Usá un usuario de 3 a 40 letras, números, puntos, guiones o guiones bajos.")
            if not 12 <= len(password) <= 160:
                raise ValueError("La contraseña debe tener entre 12 y 160 caracteres.")
            if password != request.form.get("password_confirmation"):
                raise ValueError("Las contraseñas deben coincidir.")
            clan, player = tag(fields["clan"]), tag(fields["player"])
            profile = player_verification.player_profile(store, player)
            source_clan = profile.get("clan") or {}
            if source_clan.get("tag") != clan:
                raise ValueError("Ese jugador no pertenece al clan indicado.")
            clan_name = str(source_clan.get("name") or clan)[:80]
            password_hash = generate_password_hash(password)
            with store.db(write=True) as db:
                account_security.consume_proof(db, session.get("deck_proof"), clan, player, profile, now)
                ensure_clan(db, clan, clan_name)
                if with_discord:
                    user_id, version = finish_discord_registration(db, pending, player, clan, login, password_hash)
                else:
                    user_id = db.execute("INSERT INTO users(login,password,super) VALUES (?,?,0)",
                                         (login, password_hash)).lastrowid
                    db.execute("INSERT INTO web_profiles(user_id,player,clan) VALUES (?,?,?)", (user_id, player, clan))
                    version = 1
        except ValueError as error:
            return registration_form(str(error)), 400
        except sqlite3.IntegrityError:
            message = ("Ese jugador o Discord ya está vinculado. Si ya tenés cuenta, entrá y vinculá Discord desde Mi cuenta."
                       if with_discord else "Ese usuario o tag de jugador ya está vinculado a una cuenta.")
            return registration_form(message), 409
        set_user_session(user_id, version)
        flash("Cuenta lista. El clan y Discord quedaron vinculados." if with_discord
              else "Cuenta creada. El clan quedó vinculado a tu perfil.")
        return redirect(url_for("account", _anchor="recuperacion"))

    def discord_user(db, identity):
        return db.execute("SELECT u.* FROM users u JOIN discord_logins d ON d.user_id=u.id "
                          "WHERE d.discord_id=?", (identity,)).fetchone()

    def finish_discord_registration(db, pending, player, clan, login, password_hash):
        identity = pending["identity"]
        linked = discord_user(db, identity)
        if pending["user_id"] is None:
            if linked:
                raise sqlite3.IntegrityError("Discord already linked")
            user_id = db.execute("INSERT INTO users(login,password,super) VALUES (?,?,0)",
                                 (login, password_hash)).lastrowid
            db.execute("INSERT INTO discord_logins VALUES (?,?)", (identity, user_id))
            version = 1
        else:
            if (not linked or linked["id"] != pending["user_id"] or linked["super"]
                    or linked["version"] != pending["version"]):
                raise ValueError("La cuenta de Discord cambió. Volvé a autorizarla para continuar.")
            profile = web_profiles.context(db, linked)
            if profile["player"] or profile["clan"] or profile["blocked"]:
                raise ValueError("Esta cuenta ya tiene un perfil o su acceso cambió. Volvé a iniciar sesión.")
            user_id, version = linked["id"], linked["version"] + 1
            db.execute("UPDATE users SET login=?,password=?,version=? WHERE id=?", (login, password_hash, version, user_id))
        db.execute("INSERT INTO web_profiles(user_id,player,clan) VALUES (?,?,?) "
                   "ON CONFLICT(user_id) DO UPDATE SET player=excluded.player,clan=excluded.clan",
                   (user_id, player, clan))
        return user_id, version

    def begin_discord(cfg, owner=None, checked=False, registration=False, recovery=False):
        if not discord_oauth.configured(cfg):
            abort(404)
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        session["discord_oauth"] = {"state": state, "verifier": verifier, "at": int(time.time()),
                                    "owner": owner, "turnstile": checked, "registration": registration, "recovery": recovery}
        authorization_url = discord_oauth.authorization_url(cfg, state, verifier)
        if request.method == "POST":
            return render_template("discord_continue.html", authorization_url=authorization_url)
        return redirect(authorization_url)

    @app.route("/auth/discord", methods=["GET", "POST"])
    def discord_login():
        if g.user:
            return redirect(url_for("account"))
        registration = request.args.get("registro") == "1"
        recovery = request.args.get("recuperar") == "1"
        cfg = store.get_settings()
        if not discord_oauth.configured(cfg):
            return render_login("El inicio de sesión con Discord todavía no está configurado.", cfg), 503
        if not turnstile_required(cfg, "discord"):
            return begin_discord(cfg, registration=registration, recovery=recovery)

        def challenge_form(error=None):
            return render_auth("discord_challenge.html", "discord", cfg, error=error, registration=registration, recovery=recovery)

        if request.method == "GET":
            return challenge_form()
        ip = request.remote_addr or "unknown"
        scope = hashlib.sha256(f"discord-challenge:{ip}".encode()).hexdigest()
        with store.db(write=True) as db:
            limited = registration_limited(db, scope, int(time.time()), maximum=40)
        if limited:
            return challenge_form("Probá de nuevo en unos minutos."), 429
        if challenge := check_turnstile(cfg, "discord"):
            error, status = challenge
            return challenge_form(error), status
        return begin_discord(cfg, checked=True, registration=registration, recovery=recovery)

    @app.post("/cuenta/discord")
    def discord_link_account():
        if not check_password_hash(g.user["password"], request.form.get("actual", "")[:200]):
            flash("Confirmá la contraseña actual para vincular tu cuenta.")
            return redirect(url_for("account"))
        cfg = store.get_settings()
        if not discord_oauth.configured(cfg):
            flash(discord_oauth.configuration_message(cfg))
            return redirect(url_for("account", _anchor="recuperacion"))
        if request.host_url.rstrip("/") != cfg["public_url"] and request.host != urlsplit(cfg["public_url"]).netloc:
            flash("Abrí el panel desde su URL pública para vincular Discord: " + cfg["public_url"])
            return redirect(url_for("account", _anchor="recuperacion"))
        return begin_discord(cfg, g.user["id"])

    @app.get("/auth/discord/callback")
    def discord_callback():
        attempt = session.pop("discord_oauth", {})
        given_state = request.args.get("state", "")
        if (not attempt or not given_state.isascii() or not hmac.compare_digest(attempt["state"], given_state)
                or not 0 <= int(time.time()) - attempt["at"] <= 600
                or request.args.get("iss", "https://discord.com") != "https://discord.com"):
            message = "La sesión de Discord venció o cambió de dirección. Volvé a iniciar desde la URL pública de ClashBot."
            if g.user:
                flash(message)
                return redirect(url_for("account"))
            return render_login(message), 400
        owner = attempt["owner"]
        back = ("account" if owner is not None else "recover" if attempt.get("recovery")
                else "register" if attempt.get("registration") else "index")
        if owner is not None and (not g.user or g.user["id"] != owner):
            abort(403)
        code = request.args.get("code", "")
        if not code or len(code) > 2048:
            flash("La autorización de Discord se canceló.")
            return redirect(url_for(back))
        cfg = store.get_settings()
        if not discord_oauth.configured(cfg):
            abort(404)
        if owner is None:
            checked = attempt.get("turnstile")
            if turnstile_required(cfg, "discord") and not checked:
                return redirect(url_for("discord_login", registro=1 if attempt.get("registration") else None))
            if checked:
                scope = "turnstile-discord:" + hashlib.sha256(given_state.encode()).hexdigest()
                if not turnstile.consume(store, scope, 600):
                    abort(400)
        try:
            identity = discord_oauth.discord_identity(cfg, code, attempt["verifier"])
            with store.db(write=owner is not None) as db:
                linked = discord_user(db, identity)
                profile = web_profiles.context(db, linked) if linked and not linked["super"] else None
                if owner is not None:
                    if linked and linked["id"] != owner:
                        raise ValueError("Esa cuenta de Discord ya está vinculada a otra cuenta del panel.")
                    mine = db.execute("SELECT discord_id FROM discord_logins WHERE user_id=?", (owner,)).fetchone()
                    if mine and mine["discord_id"] != identity:
                        raise ValueError("Tu cuenta del panel ya tiene otro Discord vinculado.")
                    if not linked:
                        db.execute("INSERT INTO discord_logins VALUES (?,?)", (identity, owner))
                        audit(db, "vincular login de Discord")
        except (AttributeError, ValueError, requests.RequestException, sqlite3.IntegrityError):
            flash("No pude vincular o iniciar sesión con Discord. " + discord_oauth.configuration_message(cfg))
            return redirect(url_for(back))
        if owner is not None:
            flash("Inicio de sesión con Discord vinculado.")
            return redirect(url_for("account"))
        if attempt.get("recovery"):
            if not linked or not profile or profile["blocked"] or not profile["clan"]:
                flash("No se pudo verificar una cuenta de recuperación en Discord.")
                return redirect(url_for("recover"))
            with store.db() as db:
                guild = db.execute("SELECT discord FROM clans WHERE tag=?", (profile["clan"],)).fetchone()
            try:
                if not guild or not guild["discord"] or not cfg.get("discord_token"):
                    raise ValueError
                discord(cfg["discord_token"], "GET", f"/guilds/{guild['discord']}/members/{identity}")
            except (ValueError, requests.RequestException):
                flash("Para recuperar por Discord tenés que estar en el servidor vinculado del clan.")
                return redirect(url_for("recover"))
            session.clear()
            session["discord_recovery"] = [linked["id"], linked["version"], int(time.time()) + 300]
            return redirect(url_for("recover"))
        if not linked or (profile and not (profile["clan"] or profile["player"] or profile["blocked"])):
            session.clear()
            session["discord_registration"] = {
                "identity": identity, "at": int(time.time()),
                "user_id": linked["id"] if linked else None,
                "version": linked["version"] if linked else None,
            }
            return redirect(url_for("register", metodo="discord"))
        return start_verified_session(linked)

    @app.route("/recuperar", methods=["GET", "POST"])
    def recover():
        if g.user:
            return redirect(url_for("account", _anchor="recuperacion"))
        now = int(time.time())
        if request.method == "POST":
            scope = hashlib.sha256(f"recover:{request.remote_addr}".encode()).hexdigest()
            with store.db(write=True) as db:
                if registration_limited(db, scope, now, maximum=20):
                    abort(429)
                if request.form.get("action") == "start":
                    login = request.form.get("login", "").strip().lower()[:40]
                    user = db.execute("SELECT id,version FROM users WHERE login=? AND super=0", (login,)).fetchone()
                    code = secrets.token_urlsafe(18)
                    db.execute("DELETE FROM recovery_attempts WHERE expires<=? OR code=?", (now, session.get("wa_recovery")))
                    db.execute("INSERT INTO recovery_attempts VALUES (?,?,?,?,0)",
                               (code, user["id"] if user else None, user["version"] if user else None, now + 300))
                    session["wa_recovery"] = code
                    return redirect(url_for("recover"))
                new = request.form.get("password", "")
                if 12 <= len(new) <= 160 and new == request.form.get("confirm"):
                    attempt = session.get("discord_recovery")
                    approved = db.execute("SELECT user_id,version FROM recovery_attempts WHERE code=? AND approved=1 AND expires>?",
                                          (session.get("wa_recovery"), now)).fetchone()
                    identity = tuple(approved) if approved else tuple(attempt[:2]) if attempt and attempt[2] > now else None
                    if identity:
                        result = db.execute("""UPDATE users SET password=?,version=version+1 WHERE id=? AND version=? AND super=0
                            AND EXISTS (SELECT 1 FROM web_profiles p WHERE p.user_id=users.id AND p.blocked=0)""",
                            (generate_password_hash(new), *identity))
                        if result.rowcount:
                            db.execute("DELETE FROM browser_sessions WHERE user_id=?", (identity[0],))
                            db.execute("DELETE FROM recovery_attempts WHERE user_id=?", (identity[0],))
                            session.clear()
                            flash("Contraseña actualizada. Iniciá sesión nuevamente.")
                            return redirect(url_for("index"))
            flash("La confirmación falta o venció, o las contraseñas no coinciden.")
        with store.db() as db:
            wa = db.execute("SELECT code,approved FROM recovery_attempts WHERE code=? AND expires>?",
                            (session.get("wa_recovery"), now)).fetchone()
        dc = session.get("discord_recovery")
        return render_template("recover.html", wa=wa, approved=bool(dc and dc[2]>now or wa and wa["approved"]),
                               discord_login_available=discord_oauth.configured(store.get_settings()))

    @app.post("/salir")
    def logout():
        with store.db(write=True) as db:
            db.execute("DELETE FROM browser_sessions WHERE id=?", (session.get("browser"),))
        session.clear()
        return redirect(url_for("index"))

    @app.route("/cuenta", methods=["GET", "POST"])
    def account():
        if request.method == "POST":
            if request.form.get("action") == "recovery-phone":
                try:
                    if g.user["super"] or not check_password_hash(g.user["password"], request.form.get("actual", "")[:200]):
                        raise ValueError("Confirmá tu contraseña actual.")
                    number = account_security.phone_number(request.form.get("phone", ""))
                    phone = account_security.phone_hash(app.secret_key, number)
                    with store.db(write=True) as db:
                        if not g.profile["player"] or not db.execute("SELECT 1 FROM clans WHERE tag=? AND wa_enabled=1",
                                                                        (g.profile["clan"],)).fetchone():
                            raise ValueError("Tu clan debe tener vinculado el bot de WhatsApp.")
                        db.execute("INSERT OR REPLACE INTO whatsapp_web_links VALUES (?,?,?,?,?,?,?)",
                                   (g.user["id"], secrets.token_urlsafe(18), phone, number[-4:], g.profile["clan"],
                                    g.profile["player"], int(time.time()) + 600))
                    flash("Enviá el código al bot de WhatsApp para confirmar tu número.")
                except ValueError as exc:
                    flash(str(exc))
                return redirect(url_for("account", _anchor="recuperacion"))
            new = request.form.get("password", "")
            old = request.form.get("actual", "")[:200]
            if not 12 <= len(new) <= 160 or not check_password_hash(g.user["password"], old):
                flash("Revisá la contraseña actual y usá entre 12 y 160 caracteres para la nueva.")
            else:
                with store.db(write=True) as db:
                    db.execute("UPDATE users SET password=?,version=version+1 WHERE id=? AND version=?",
                               (generate_password_hash(new), g.user["id"], g.user["version"]))
                    audit(db, "cambiar contraseña")
                session.clear()
                return redirect(url_for("index"))
        with store.db() as db:
            discord_linked = bool(db.execute("SELECT 1 FROM discord_logins WHERE user_id=?", (g.user["id"],)).fetchone())
            recovery_phone = db.execute("SELECT suffix FROM recovery_phones WHERE user_id=?", (g.user["id"],)).fetchone()
            whatsapp_code = db.execute("SELECT code FROM whatsapp_web_links WHERE user_id=? AND expires>?",
                                       (g.user["id"], int(time.time()))).fetchone()
        return render_template("account.html", whatsapp_code=whatsapp_code, discord_linked=discord_linked, recovery_phone=recovery_phone,
                               discord_configuration=discord_oauth.configuration_message(store.get_settings()),
                               migration_notice=MIGRATION_NOTICE if session.get("membership") == "migrate" else None,
                               discord_login_available=discord_oauth.configured(store.get_settings()))

    @app.post("/cuenta/migrar")
    def web_migration():
        if g.user["super"]:
            abort(403)
        now = int(time.time())
        scope = f"web-migration:{g.user['id']}"
        with store.db(write=True) as db:
            if registration_limited(db, scope, now, maximum=8):
                flash("Probá de nuevo en unos minutos.")
                return redirect(url_for("account", _anchor="migracion"))
        try:
            player = g.profile["player"] or tag(request.form.get("player"))
            clan = tag(request.form.get("clan") or g.profile["clan"])
            profile = player_verification.player_profile(store, player)
            source_clan = profile.get("clan") or {}
            if source_clan.get("tag") != clan:
                raise ValueError("Ese jugador no pertenece al clan indicado.")
            name = str(source_clan.get("name") or clan)[:80]
            old = g.profile["clan"]
            with store.db(write=True) as db:
                current = db.execute("SELECT version FROM users WHERE id=?", (g.user["id"],)).fetchone()
                if not current or current["version"] != g.user["version"]:
                    abort(409)
                if not g.profile["player"]:
                    account_security.consume_proof(db, session.get("deck_proof"), clan, player, profile, now)
                ensure_clan(db, clan, name)
                db.execute("""INSERT INTO web_profiles(user_id,player,clan) VALUES (?,?,?)
                    ON CONFLICT(user_id) DO UPDATE SET player=excluded.player,clan=excluded.clan""",
                           (g.user["id"], player, clan))
                db.execute("DELETE FROM web_veterans WHERE user_id=? AND clan!=?", (g.user["id"], clan))
                db.execute("DELETE FROM access WHERE user_id=? AND clan!=?", (g.user["id"], clan))
                db.execute("DELETE FROM followed_clans WHERE user_id=? AND clan!=?", (g.user["id"], clan))
                if old and old != clan:
                    audit(db, f"Migró el perfil {player} a {clan}", old)
                audit(db, f"Verificó el perfil {player}", clan)
                db.execute("UPDATE users SET version=version+1 WHERE id=?", (g.user["id"],))
            session["version"] = g.user["version"] + 1
            session.pop("membership", None)
            session["membership_checked"] = now
            flash("Perfil verificado. Tu cuenta ya está vinculada al clan.")
            return redirect(url_for("index"))
        except (ValueError, sqlite3.IntegrityError) as error:
            flash("Ese tag de jugador ya pertenece a otra cuenta." if isinstance(error, sqlite3.IntegrityError) else str(error))
            return redirect(url_for("account", _anchor="migracion"))

    @app.route("/configuracion", methods=["GET", "POST"])
    def admin_panel():
        require_super()
        if request.method == "POST":
            action = request.form.get("action")
            try:
                if action == "settings":
                    settings = store.get_settings()
                    changes = {}
                    for key in SETTING_FIELDS:
                        value = request.form.get(key, "").strip()
                        if len(value) > 1024:
                            raise ValueError("Uno de los valores es demasiado largo.")
                        if key in SECRET_FIELDS and not value and request.form.get(f"clear_{key}") != "1":
                            continue
                        changes[key] = value
                    invite = changes.get("project_discord")
                    if invite and not re.fullmatch(r"https://(?:discord\.gg/|discord\.com/invite/)[A-Za-z0-9_-]+/?", invite):
                        raise ValueError("Ingresá un enlace de invitación válido de Discord.")
                    public = changes.get("public_url", "")
                    if public:
                        parsed = urlsplit(public)
                        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                                or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
                            raise ValueError("Ingresá una URL HTTPS pública sin ruta.")
                        changes["public_url"] = public.rstrip("/")
                    for key, pattern in {"discord_app": r"\d{16,22}", suggestions.DISCORD_CHANNEL: r"[0-9]{16,22}", "discord_key": r"[0-9a-fA-F]{64}",
                                         "discord_token": r"[A-Za-z0-9_.-]+",
                                         "telegram_token": r"\d+:[A-Za-z0-9_-]+"}.items():
                        if changes.get(key) and not re.fullmatch(pattern, changes[key]):
                            raise ValueError(f"Formato inválido en {SETTING_FIELDS[key]}.")
                    if not re.fullmatch(r"[1-5]", changes.get("royale_rate", "3") or "3"):
                        raise ValueError("El límite admite de 1 a 5 consultas por segundo.")
                    if changes.get("telegram_token", settings.get("telegram_token")) != settings.get("telegram_token"):
                        changes["telegram_name"] = ""
                    store.set_settings(changes)
                    with store.db(write=True) as db:
                        audit(db, "guardar configuración general")
                    flash("Configuración guardada.")
                elif action == "turnstile":
                    store.set_settings(turnstile.configuration(request.form, store.get_settings()))
                    with store.db(write=True) as db:
                        audit(db, "actualizar Cloudflare Turnstile")
                    flash("Configuración de Turnstile guardada.")
                    return redirect(url_for("admin_panel", _anchor="turnstile"))
                elif action == "discord":
                    cfg = store.get_settings()
                    if not (cfg.get("discord_token") and cfg.get("discord_app")):
                        raise ValueError("Guardá el token y el ID de Discord primero.")
                    discord(cfg["discord_token"], "PUT", f"/applications/{cfg['discord_app']}/commands", COMMANDS)
                    flash("Comandos de Discord registrados.")
                elif action in ("telegram-invite", "telegram"):
                    cfg = store.get_settings()
                    token = cfg.get("telegram_token")
                    if not token:
                        raise ValueError("Guardá el token de Telegram primero.")
                    bot = telegram(token, "getMe", {})
                    username = bot.get("username", "")
                    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
                        raise ValueError("Telegram no devolvió un nombre de bot válido.")
                    store.set_settings({"telegram_name": username})
                    if action == "telegram-invite":
                        flash("Invitación de Telegram habilitada en el lobby.")
                        return redirect(url_for("admin_panel"))
                    public_url = cfg.get("public_url", "")
                    if not public_url:
                        raise ValueError("La invitación ya está disponible. Guardá la URL pública para configurar el webhook.")
                    if urlsplit(public_url).port not in (None, 443, 80, 88, 8443):
                        raise ValueError("La invitación ya está disponible. Para el webhook, Telegram admite los puertos 443, 80, 88 y 8443.")
                    telegram(token, "setWebhook", {"url": public_url + "/integraciones/telegram",
                             "secret_token": tg_secret, "allowed_updates": ["message"]})
                    telegram(token, "setMyCommands", {"commands": [
                        {"command": "ranking", "description": "Ranking del clan. Escribí /ayuda para ver opciones."},
                        {"command": "participacion", "description": "Participación semanal y mensual"},
                        {"command": "clan", "description": "Información del clan"},
                        {"command": "torneo", "description": "Tabla del torneo seguido por el clan"},
                        {"command": "preguntar", "description": "Consultá sobre el clan y los comandos con IA"},
                        {"command": "registrar", "description": "Registrá tu jugador de Clash Royale por privado"},
                        {"command": "sugerencias_bot", "description": "Enviá una sugerencia por privado para tu clan o el bot"},
                        {"command": "ayuda", "description": "Comandos disponibles"}]})
                    flash("Webhook y comandos de Telegram configurados.")
                elif action in ("add-royale-key", "remove-royale-key"):
                    with store.db(write=True) as db:
                        if action == "add-royale-key":
                            token = request.form.get("extra_key", "").strip()
                            if not re.fullmatch(r"[A-Za-z0-9._-]{12,1024}", token):
                                raise ValueError("Ingresá una API key válida sin espacios.")
                            digest = hashlib.sha256(token.encode()).hexdigest()
                            primary = db.execute("SELECT secret FROM settings WHERE key='royale_key'").fetchone()
                            if ((primary and store.crypto.decrypt(primary["secret"]).decode() == token)
                                    or db.execute("SELECT 1 FROM royale_keys WHERE digest=?", (digest,)).fetchone()):
                                raise ValueError("Esa clave ya está guardada.")
                            if db.execute("SELECT COUNT(*) FROM royale_keys").fetchone()[0] >= 8:
                                raise ValueError("Podés guardar hasta ocho claves de respaldo.")
                            db.execute("INSERT INTO royale_keys VALUES (?,?)", (digest, store.crypto.encrypt(token.encode())))
                        else:
                            db.execute("DELETE FROM royale_keys WHERE digest=?", (request.form.get("digest"),))
                        audit(db, "actualizar claves de Clash Royale")
                    flash("Claves de respaldo actualizadas.")
                elif action == "add":
                    clan = tag(request.form.get("clan"))
                    with store.db(write=True) as db:
                        db.execute("INSERT INTO clans(tag,name,added) VALUES (?,?,?)", (clan, clan, int(time.time())))
                        audit(db, "alta de clan", clan)
                    flash("Clan agregado. El sincronizador comprobará el tag en la próxima ronda.")
                elif action in ("grant", "revoke", "reset"):
                    clan = tag(request.form.get("clan")) if action != "reset" else None
                    login = request.form.get("login", "").strip().lower()
                    password = request.form.get("password", "")
                    role = request.form.get("role")
                    if not LOGIN.fullmatch(login):
                        raise ValueError("Usá de 3 a 40 letras, números, puntos, guiones o guiones bajos.")
                    with store.db(write=True) as db:
                        user = db.execute("SELECT * FROM users WHERE login=?", (login,)).fetchone()
                        if user and user["super"]:
                            raise ValueError("Esta cuenta se administra desde Mi cuenta.")
                        if action == "grant":
                            if role not in ("lider", "sublider"):
                                raise ValueError("Elegí un rol válido.")
                            if user:
                                linked = web_profiles.context(db, user)
                                if linked["blocked"] or (linked["clan"] and linked["clan"] != clan):
                                    raise ValueError("La cuenta está suspendida o vinculada a otro clan.")
                            if not user:
                                if not 12 <= len(password) <= 160:
                                    raise ValueError("Para una cuenta nueva, ingresá una contraseña de 12 a 160 caracteres.")
                                user_id = db.execute("INSERT INTO users(login,password,super) VALUES (?,?,0)",
                                                     (login, generate_password_hash(password))).lastrowid
                            else:
                                user_id = user["id"]
                            db.execute("INSERT OR REPLACE INTO access VALUES (?,?,?)", (user_id, clan, role))
                            if user:
                                db.execute("UPDATE users SET version=version+1 WHERE id=?", (user_id,))
                        elif action == "revoke" and user:
                            db.execute("DELETE FROM access WHERE user_id=? AND clan=?", (user["id"], clan))
                            db.execute("DELETE FROM web_permissions WHERE clan=? AND subject=?", (clan, f"co:{user['id']}"))
                            db.execute("UPDATE users SET version=version+1 WHERE id=?", (user["id"],))
                        elif action == "reset" and user:
                            if not 12 <= len(password) <= 160:
                                raise ValueError("Ingresá una contraseña de 12 a 160 caracteres.")
                            db.execute("UPDATE users SET password=?,version=version+1 WHERE id=?",
                                       (generate_password_hash(password), user["id"]))
                        else:
                            raise ValueError("No se encontró el usuario.")
                        audit(db, f"{action} acceso de {login}", clan)
                    flash("Accesos actualizados.")
                else:
                    abort(400)
            except (ValueError, requests.RequestException, sqlite3.IntegrityError) as error:
                flash(str(error) if isinstance(error, ValueError) and not isinstance(error, requests.RequestException)
                      else "No se pudo completar la acción. Revisá los datos o el estado de la integración.")
            return redirect(url_for("admin_panel"))
        cfg = store.get_settings()
        with store.db() as db:
            clans = db.execute("SELECT * FROM clans ORDER BY name").fetchall()
            accounts = db.execute("SELECT u.login,a.clan,a.role FROM access a JOIN users u ON u.id=a.user_id "
                                  "ORDER BY a.clan,u.login").fetchall()
            audit_rows = db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 30").fetchall()
        spare_keys = [(digest, key[-4:]) for digest, key in store.get_royale_keys()]
        return render_template("admin.html", cfg=cfg, fields=SETTING_FIELDS, secret_fields=SECRET_FIELDS,
                               clans=clans, accounts=accounts, audit_rows=audit_rows,
                               spare_keys=spare_keys, turnstile_disabled=app.config["TURNSTILE_DISABLED"])

    @app.post("/configuracion/incidente")
    def access_incident():
        require_super()
        try:
            clan = tag(request.form.get("clan"))
            login = request.form.get("login", "").strip().lower()
            action = request.form.get("action")
            if action not in {"suspend", "restore", "release"}:
                raise ValueError("Elegí una acción válida.")
            with store.db(write=True) as db:
                user = db.execute("SELECT * FROM users WHERE login=? AND super=0", (login,)).fetchone()
                if not user:
                    raise ValueError("No encontré esa cuenta del clan.")
                profile = web_profiles.context(db, user)
                if profile["clan"] != clan:
                    raise ValueError("La cuenta indicada pertenece a otro clan.")
                uid = user["id"]
                if action == "release":
                    db.execute("DELETE FROM access WHERE user_id=?", (uid,))
                    db.execute("DELETE FROM followed_clans WHERE user_id=?", (uid,))
                    db.execute("DELETE FROM web_permissions WHERE subject IN (?,?)", (f"co:{uid}", f"player:{uid}"))
                db.execute("""INSERT INTO web_profiles(user_id,player,clan,blocked) VALUES (?,?,?,?)
                    ON CONFLICT(user_id) DO UPDATE SET player=excluded.player,blocked=excluded.blocked""",
                           (uid, None if action == "release" else profile["player"], clan, int(action != "restore")))
                db.execute("UPDATE users SET version=version+1 WHERE id=?", (uid,))
                label = {"suspend": "Suspendió", "restore": "Rehabilitó", "release": "Desvinculó el tag y suspendió"}[action]
                audit(db, f"{label} la cuenta {login} por revisión de identidad", clan)
            flash("Cuenta actualizada. Las sesiones anteriores quedaron cerradas.")
        except ValueError as error:
            flash(str(error))
        return redirect(url_for("admin_panel", _anchor="identidad"))

    @app.get("/configuracion/cartas")
    def admin_cards():
        require_super()
        search = request.args.get("q", "").strip()[:80]
        with store.db() as db:
            cards = card_catalog.rows_for_admin(db, search)
        return render_template("admin_cards.html", cards=cards, search=search, name_limit=card_catalog.NAME_LIMIT)

    @app.post("/configuracion/cartas/<int:card_id>")
    def admin_card_update(card_id):
        require_super()
        if card_id > 2**31 - 1:
            abort(404)
        action = request.form.get("action")
        if action not in {"save", "reset"}:
            abort(400)
        search = request.form.get("q", "").strip()[:80]
        href = url_for("admin_cards", q=search or None, _anchor=f"carta-{card_id}")
        name = " ".join(request.form.get("name", "").split())
        if action == "save" and not 1 <= len(name) <= card_catalog.NAME_LIMIT:
            flash(f"El nombre tiene que tener entre 1 y {card_catalog.NAME_LIMIT} caracteres.")
            return redirect(href)
        with store.db(write=True) as db:
            card = db.execute("SELECT name_en,name_es FROM card_catalog WHERE id=?", (card_id,)).fetchone()
            if not card:
                abort(404)
            automatic = card["name_es"] or card["name_en"]
            custom = name if action == "save" and name != automatic else None
            db.execute("UPDATE card_catalog SET custom_name=? WHERE id=?", (custom, card_id))
            audit(db, f"editar nombre de carta {card_id}" if custom else f"restaurar nombre de carta {card_id}")
        # A search for the old custom label might otherwise hide the card just edited.
        if search and card_catalog.search_key(search) not in card_catalog.search_key(
                f"{card_id} {card['name_en']} {card['name_es'] or ''} {custom or ''}"):
            href = url_for("admin_cards", _anchor=f"carta-{card_id}")
        flash("Nombre de la carta guardado." if custom else "La carta usa el nombre automático.")
        return redirect(href)

    def ai_key_form(name, provider):
        field = f"{name}_key"
        key = request.form.get(field, "").strip()
        if request.form.get(f"clear_{field}") == "1":
            return ""
        if key and not re.fullmatch(r"[!-~]{12,512}", key):
            raise ValueError(f"Revisá el formato de la clave API de {provider.label}.")
        return key or None

    def ai_budget_form(value):
        budget = value.replace(",", ".").strip()
        if not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,2})?", budget):
            raise ValueError("Ingresá un presupuesto entre US$0 y US$999,99 con hasta dos decimales.")
        dollars, _, cents = budget.partition(".")
        return int(dollars) * 1_000_000 + int(cents.ljust(2, "0")) * 10_000

    @app.route("/clan/<clan>/ia", methods=["GET", "POST"])
    @app.route("/configuracion/ia/clan/<clan>/claves", methods=["GET", "POST"])
    def clan_ai_keys(clan):
        require_super()
        info = can_access(clan)
        if request.method == "POST":
            try:
                keys = {name: ai_key_form(name, provider) for name, provider in clan_ai.PROVIDERS.items()}
                with store.db(write=True) as db:
                    for name, key in keys.items():
                        if key is None:
                            continue
                        if key:
                            db.execute("""
                                INSERT OR REPLACE INTO ai_clan_keys VALUES (?,?,?)
                            """, (clan, name, store.crypto.encrypt(key.encode())))
                        else:
                            db.execute("DELETE FROM ai_clan_keys WHERE clan=? AND provider=?", (clan, name))
                    audit(db, "actualizar claves de IA asignadas al clan", clan)
                flash("Claves del clan guardadas.")
            except ValueError as error:
                flash(str(error))
            return redirect(url_for("clan_ai_keys", clan=clan))
        with store.db() as db:
            keys_saved = {row[0] for row in db.execute("SELECT provider FROM ai_clan_keys WHERE clan=?", (clan,))}
            policy = db.execute("SELECT mode,chain FROM ai_clan_routing WHERE clan=?", (clan,)).fetchone()
            chain = json.loads(policy["chain"]) if policy else []
        return render_template("clan_ai_keys.html", clan=info, providers=clan_ai.PROVIDERS, keys_saved=keys_saved, chain=chain)

    @app.route("/configuracion/ia", methods=["GET", "POST"])
    def admin_ai():
        require_super()
        current_month = datetime.now(TZ).strftime("%Y-%m")
        month = request.args.get("mes", current_month)
        if not re.fullmatch(r"20[0-9]{2}-(?:0[1-9]|1[0-2])", month) or month > current_month:
            month = current_month
        clan_filter = request.args.get("clan", "")
        if not re.fullmatch(r"#[0289PYLQGRJCUV]{3,15}", clan_filter):
            clan_filter = ""
        search = request.args.get("usuario", "").strip()[:90]
        order = "costo" if request.args.get("orden") == "costo" else "tokens"
        provider_filter = request.args.get("proveedor", "")
        if provider_filter not in clan_ai.PROVIDERS:
            provider_filter = ""
        page = min(max(request.args.get("pagina", 1, type=int), 1), 10000)
        if request.method == "POST":
            action = request.form.get("action")

            def daily_limit(minimum, maximum):
                value = request.form.get("daily_limit", "")
                if not re.fullmatch(r"[0-9]{1,5}", value) or not minimum <= int(value) <= maximum:
                    raise ValueError(f"Ingresá un límite diario entre {minimum} y {maximum}.")
                return int(value)

            try:
                if action == "settings":
                    cfg = {"ai_budget": str(ai_budget_form(request.form.get("budget", ""))),
                           "ai_user_daily": str(daily_limit(0, 1000))}
                    selected = request.form.get("provider", clan_ai.DEFAULT_PROVIDER)
                    if selected != "off" and selected not in clan_ai.PROVIDERS:
                        raise ValueError("Elegí un proveedor de IA válido.")
                    cfg["ai_provider"] = selected
                    backups = [request.form[field] for field in ("backup1", "backup2") if request.form.get(field)]
                    if selected == "off":
                        backups = []
                    else:
                        ai_routing.validate_chain([selected + ":general", *backups], allowed_sources={"general"})
                    cfg["ai_backups"] = json.dumps(backups)
                    for name, provider in clan_ai.PROVIDERS.items():
                        key = ai_key_form(name, provider)
                        if key is not None:
                            cfg[f"{name}_key"] = key
                        if name != clan_ai.DEFAULT_PROVIDER:
                            cfg[f"{name}_paid"] = "1" if request.form.get(f"{name}_paid") == "1" else ""
                    store.set_settings(cfg)
                    with store.db(write=True) as db:
                        audit(db, f"ajustar configuración de IA (proveedor: {selected})")
                elif action == "clan":
                    target = tag(request.form.get("clan"))
                    limit = daily_limit(1, 10000)
                    active = request.form.get("enabled") == "1"
                    mode = request.form.get("mode", "inherit")
                    if mode not in {"inherit", "fixed", "auto"}:
                        raise ValueError("Elegí cómo se asigna el proveedor del clan.")
                    fields = ("primary",) if mode == "fixed" else ("primary", "next1", "next2")
                    chain = [] if mode == "inherit" else ai_routing.validate_chain(
                        [request.form[field] for field in fields if request.form.get(field)])
                    if mode != "inherit" and (not request.form.get("primary") or len(chain) < (2 if mode == "auto" else 1)):
                        raise ValueError("Elegí un proveedor principal y al menos un respaldo para el modo automático."
                                         if mode == "auto" else "Elegí un proveedor principal para el modo fijo.")
                    budget = request.form.get("clan_budget", "").strip()
                    cap = ai_budget_form(budget) if budget else None
                    with store.db(write=True) as db:
                        if not db.execute("SELECT 1 FROM clans WHERE tag=?", (target,)).fetchone():
                            abort(404)
                        db.execute("INSERT OR REPLACE INTO ai_clan_limits VALUES (?,?,?)", (target, active, limit))
                        db.execute("INSERT OR REPLACE INTO ai_clan_routing VALUES (?,?,?,?)",
                                   (target, mode, json.dumps(chain), cap))
                        audit(db, "ajustar IA del clan", target)
                elif action == "user":
                    platform = request.form.get("platform")
                    actor = request.form.get("actor", "")
                    if platform not in {"whatsapp", "telegram"} or not re.fullmatch(r"[0-9a-f]{64}", actor):
                        abort(400)
                    restore = request.form.get("reset") == "1"
                    with store.db(write=True) as db:
                        if not db.execute(
                            "SELECT 1 FROM ai_user_limits WHERE platform=? AND actor=? UNION ALL "
                            "SELECT 1 FROM ai_usage WHERE platform=? AND actor=? LIMIT 1", (platform, actor, platform, actor)
                        ).fetchone():
                            abort(404)
                        if restore:
                            db.execute("DELETE FROM ai_user_limits WHERE platform=? AND actor=?", (platform, actor))
                        else:
                            db.execute("INSERT OR REPLACE INTO ai_user_limits VALUES (?,?,?)",
                                       (platform, actor, daily_limit(0, 1000)))
                        audit(db, f"ajustar límite de IA para {platform} {actor[:12]}")
                else:
                    abort(400)
                flash("Configuración de IA guardada.")
            except ValueError as error:
                flash(str(error))
            return redirect(url_for("admin_ai", mes=month, clan=clan_filter, usuario=search, orden=order, proveedor=provider_filter, pagina=page))
        cfg = store.get_settings()
        with store.db() as db:
            plans = {row["clan"]: dict(row, order=json.loads(row["chain"]))
                     for row in db.execute("SELECT * FROM ai_clan_routing")}
        totals, clans, users, has_next, recent = clan_ai.usage_summary(
            store, month, clan_filter, search, page, order, provider_filter)
        return render_template("admin_ai.html", providers=clan_ai.PROVIDERS, recent=recent, plans=plans,
                               backups=json.loads(cfg.get("ai_backups", "[]")),
                               selected=cfg.get("ai_provider", clan_ai.DEFAULT_PROVIDER),
                               provider_filter=provider_filter, default_provider=clan_ai.DEFAULT_PROVIDER,
                               keys_saved={name: bool(cfg.get(f"{name}_key")) for name in clan_ai.PROVIDERS},
                               paid={name: cfg.get(f"{name}_paid") == "1" for name in clan_ai.PROVIDERS},
                               budget=int(cfg.get("ai_budget", clan_ai.DEFAULT_BUDGET)) / 1_000_000,
                               user_default=int(cfg.get("ai_user_daily", clan_ai.DEFAULT_USER_DAILY)),
                               clan_default=clan_ai.DEFAULT_CLAN_DAILY, month=month, current_month=current_month,
                               totals=totals, clans=clans, users=users, clan_filter=clan_filter,
                               search=search, order=order, page=page, has_next=has_next)

    @app.post("/configuracion/respaldo.sqlite3")
    def admin_backup():
        require_super()
        today = datetime.now(TZ).date()
        return database_download(f"clash-royale-bot-completo-{today}.sqlite3",
                                 lambda path: save_full_database(store, path))

    @app.post("/clan/<clan>/historial.sqlite3")
    def clan_history(clan):
        info = can_access(clan)
        if not (g.user["super"] or info["role"] in ("lider", "sublider")):
            abort(403)
        today = datetime.now(TZ).date()
        return database_download(f"historial-{clan[1:]}-{today}.sqlite3",
                                 lambda path: save_clan_history(store, path, info, today))

    @app.get("/clan/<clan>")
    def dashboard(clan):
        info = can_access(clan)
        today = datetime.now(TZ).date()
        with store.db() as db:
            history_expiring = expiring_history(db, clan, today)
            trends = clan_trends.overview(db, clan)
            race = db.execute("SELECT standings FROM river_standings WHERE clan=?", (clan,)).fetchone()
            standings = sorted(json.loads(race["standings"]), key=lambda item: (-item["fame"], item["name"].casefold())) if race else []
            war = db.execute("SELECT COUNT(CASE WHEN decks_today>0 THEN 1 END),COALESCE(SUM(decks_today),0),COALESCE(SUM(fame),0) FROM members WHERE clan=? AND present=1", (clan,)).fetchone()
            mission = db.execute("""SELECT m.*,(SELECT COUNT(*) FROM mission_completions f WHERE f.clan=m.clan AND f.day=m.day) AS completed
                FROM mission_days m WHERE m.clan=? AND m.day=?""", (clan, today.isoformat())).fetchone()
        selected = request.args.get("metric", "participacion-semanal")
        if selected not in METRICS:
            selected = "copas-semanal"
        return render_template("dashboard.html", clan=info, metrics=METRICS, selected=selected, today=today, oldest=oldest_day(today),
                               history_download=bool(g.user["super"] or info["role"]),
                               trends=trends, history_expiring=history_expiring, notice_days=NOTICE_DAYS, standings=standings, war=war,
                               active_mission=mission, mission_title=missions.TEMPLATES.get(mission["template"], ("Misión sin instrucciones disponibles",))[0] if mission else None,
                               roles=ROLES, participation_note=PARTICIPATION_NOTE, manager=bool(g.user["super"] or info["role"] == "lider"))

    def filters():
        metric = request.args.get("metric", "copas-semanal")
        today = datetime.now(TZ).date()
        try:
            day = date.fromisoformat(request.args.get("date", today.isoformat()))
        except ValueError:
            abort(400)
        if metric not in METRICS or not oldest_day(today) <= day <= today:
            abort(400)
        return metric, day, today

    @app.get("/m/assets/<path:filename>")
    def deck_share_asset(filename):
        if filename not in {"royale.css", "royale.js"} and not re.fullmatch(r"images/card-catalog/[0-9]+\.png", filename):
            abort(404)
        return app.send_static_file(filename)

    @app.get("/m/<code>")
    def deck_share(code):
        with store.db() as db:
            cards = shared_deck(db, code)
        if not cards:
            abort(404)
        return render_template("deck_share.html", cards=cards, game_url=game_deck_url(cards))

    @app.get("/clan/<clan>/actividad")
    def clan_activity(clan):
        info = can_access(clan, permission="activity")
        today = datetime.now(TZ).date()
        earliest = oldest_day(today)
        try:
            day = date.fromisoformat(request.args.get("fecha") or today.isoformat())
            minimum = int(request.args.get("minimo") or 0)
            if not earliest <= day <= today or not 0 <= minimum <= 10000000:
                raise ValueError
        except ValueError:
            abort(400)
        keyword = request.args.get("jugador", "").strip()[:80]
        metric = request.args.get("metrica", "score")
        state = request.args.get("estado", "")
        labels = {"score": "Puntos", "donations": "Donaciones", "river": "Batallas del río", "decks": "Mazos de guerra"}
        if metric not in labels:
            abort(400)
        with store.db() as db:
            rows = participation_days(db, clan, day, day)
            known = {item["tag"]: item for item in reports.member_activity(db, clan, int(time.time()),
                                                                          reports.preferences(db, info)["inactive_days"])}
        filtered = []
        for item in rows:
            active = any(item[key] for key in ("donations", "river", "decks", "mission_points"))
            if (keyword.casefold() not in f"{item['name']} {item['tag']}".casefold() or item[metric] < minimum
                    or state == "active" and not active or state == "idle" and active
                    or state == "mission" and not item["mission_points"]
                    or state == "war" and (not item["war_observed"] or item["decks"] or item["river"])):
                continue
            filtered.append(dict(item, active=active, details=known.get(item["tag"])))
        totals = {
            "active": sum(any(item[key] for key in ("donations", "river", "decks", "mission_points")) for item in rows),
            "donations": sum(item["donations"] for item in rows),
            "decks": sum(item["decks"] for item in rows),
            "score": sum(item["score"] for item in rows),
        }
        return render_template("activity.html", clan=info, rows=filtered, day=day, earliest=earliest,
                               today=today, keyword=keyword, metric=metric, labels=labels, minimum=minimum, state=state,
                               totals=totals)

    @app.route("/clan/<clan>/participacion", methods=["GET", "POST"])
    def clan_points(clan):
        info = can_access(clan, permission="points")
        today = datetime.now(TZ).date().isoformat()
        if request.method == "POST":
            try:
                config = {key: int(request.form.get(key, "")) if key + "_enabled" in request.form else 0
                          for key in participation_rules.LABELS}
                config["cap"] = int(request.form.get("cap", ""))
                if not 1 <= config["cap"] <= 500 or any(not 0 <= config[key] <= 100 for key in participation_rules.LABELS):
                    raise ValueError
                with store.db(write=True) as db:
                    before = participation_rules.rule_at(db, clan, today)
                    db.execute("""INSERT INTO participation_rules VALUES (?,?,?)
                        ON CONFLICT(clan,since) DO UPDATE SET settings=excluded.settings""",
                               (clan, today, json.dumps(config)))
                    db.execute("DELETE FROM participation_hourly WHERE clan=?", (clan,))
                    detail = ", ".join(f"{key}: {before[key]} → {value}" for key, value in config.items() if before[key] != value)
                    audit(db, "Cambió reglas de participación" + (f" ({detail})" if detail else ""), clan)
                flash("Reglas guardadas a partir de hoy. Se conservaron las reglas de fechas anteriores.")
            except ValueError:
                flash("Ingresá puntos entre 0 y 100 y un tope diario entre 1 y 500.")
            return redirect(url_for("clan_points", clan=clan))
        with store.db() as db:
            current = participation_rules.rule_at(db, clan, today)
        return render_template("points.html", clan=info, config=current, labels=participation_rules.LABELS)

    @app.get("/clan/<clan>/resumen")
    def clan_overview(clan):
        can_access(clan, permission="activity")
        metric = request.args.get("metric", "copas-semanal")
        if metric not in PERIODIC and metric not in PARTICIPATION_METRICS and metric not in OVERVIEW_DAILY:
            abort(400)
        today = datetime.now(TZ).date()
        try:
            end = date.fromisoformat(request.args.get("date") or today.isoformat())
            if not oldest_day(today) <= end <= today:
                raise ValueError
        except ValueError:
            abort(400)
        start = max(end - timedelta(days=13), oldest_day(today)) if request.args.get("window") == "14" else None
        with store.db() as db:
            return jsonify(overview_data(db, clan, metric, end, start=start))

    @app.get("/clan/<clan>/datos")
    def clan_data(clan):
        info = can_access(clan)
        metric, day, today = filters()
        with store.db() as db:
            ranking = get_ranking(db, clan, metric, day, today) if info["permissions"].get("rankings") else []
            if request.args.get("light") != "1":
                add_podium_decks(db, clan, metric, day, ranking, all_players=True)
            prefs = reports.preferences(db, info)
            activity = reports.member_activity(db, clan, int(time.time()), prefs["inactive_days"]) if info["permissions"].get("activity") else []
            totals = db.execute("SELECT COUNT(*),COALESCE(SUM(decks_today),0) FROM members WHERE clan=? AND present=1", (clan,)).fetchone()
            fields = ("tag", "name", "role", "trophies", "donations", "received", "fame", "decks", "decks_today",
                      "checked", "gap", "activity_at", "inactive", "week_minutes", "month_minutes")
            members = [{key: player[key] for key in fields} for player in activity]
            hour = db.execute("SELECT updated FROM participation_hourly WHERE clan=? AND metric=? AND day=?",
                              (clan, metric, day.isoformat())).fetchone() if metric in PARTICIPATION_METRICS else None
        coverage_start = midnight(max(period_start(metric, day), oldest_day(today))) if metric in PERIODIC or metric in PARTICIPATION_METRICS else None
        return jsonify(ranking=ranking, members=members, participation_updated=hour["updated"] if hour else None, oldest=oldest_day(today).isoformat(),
                       coverage_start=coverage_start, classic_updated=info["updated"], river_updated=info["river_updated"],
                       score=info["score"], war_trophies=info["war_trophies"], name=info["name"], added=info["added"], members_total=totals[0], decks_today=totals[1])

    @app.get("/clan/<clan>/exportar.csv")
    def export(clan):
        can_access(clan, permission="rankings")
        metric, day, today = filters()
        def safe(value):
            value = str(value)
            return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")) else value
        stream = io.StringIO()
        writer = csv.writer(stream)
        with store.db() as db:
            if request.args.get("history") == "1":
                if metric in PARTICIPATION_METRICS:
                    writer.writerow(["fecha", "tag", "jugador", "donaciones", "batallas_del_rio", "mazos",
                                     "guerra_observada", "puntos", "puntos_misiones"])
                    for row in participation_days(db, clan, oldest_day(today), today):
                        writer.writerow([row["day"], safe(row["tag"]), safe(safe_name(row["name"])), row["donations"],
                                         row["river"], row["decks"], row["war_observed"], row["score"], row["mission_points"]])
                elif metric in PERIODIC:
                    field = METRICS[metric][1]
                    writer.writerow(["fecha_local", "tag", "jugador", METRICS[metric][0]])
                    for row in db.execute(
                            f"SELECT played,tag,name,{field} FROM battles WHERE clan=? AND {field}>0 "
                            "AND played>=? AND played<? ORDER BY played,tag",
                            (clan, midnight(oldest_day(today)), midnight(today + timedelta(days=1)))):
                        played, player, name, value = row
                        writer.writerow([datetime.fromtimestamp(played, TZ).isoformat(), safe(player), safe(safe_name(name)), value])
                else:
                    field = METRICS[metric][1]
                    writer.writerow(["fecha", "tag", "jugador", METRICS[metric][0]])
                    for row in db.execute(
                            f"SELECT day,tag,name,{field} FROM daily WHERE clan=? AND day BETWEEN ? AND ? ORDER BY day,tag",
                            (clan, oldest_day(today).isoformat(), today.isoformat())):
                        snapshot_day, player, name, value = row
                        writer.writerow([snapshot_day, safe(player), safe(safe_name(name)), value])
            else:
                participation_fields = ("donations", "river", "decks", "war_observed", "days_without_decks", "mission_points")
                header = ["fecha_de_corte", "puesto", "tag", "jugador", METRICS[metric][0]]
                if metric in PARTICIPATION_METRICS:
                    header += ["donaciones", "batallas_del_rio", "mazos", "dias_de_guerra_observados", "dias_sin_mazos", "puntos_misiones"]
                writer.writerow(header)
                for row in get_ranking(db, clan, metric, day, today):
                    values = [day.isoformat(), row["position"], safe(row["tag"]), safe(safe_name(row["name"])), row["score"]]
                    if metric in PARTICIPATION_METRICS:
                        values.extend(row[field] for field in participation_fields)
                    writer.writerow(values)
        return Response("\ufeff" + stream.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{clan[1:]}-{metric}-{day}.csv"'})

    @app.route("/clan/<clan>/misiones", methods=["GET", "POST"])
    def clan_missions(clan):
        info = can_access(clan)
        manager = bool(g.user["super"] or info["role"] == "lider")
        if not (info["permissions"].get("missions") or info["permissions"].get("launch")) or (not manager and request.method == "POST"):
            abort(404)
        now = datetime.now(TZ)
        today = now.date()
        with store.db() as db:
            choice = missions.selection(db, clan)
            saved = db.execute("SELECT * FROM mission_config WHERE clan=?", (clan,)).fetchone()
            mission = db.execute("""
                SELECT * FROM mission_days WHERE clan=? AND day=?
            """, (clan, today.isoformat())).fetchone()
            completed = db.execute("""
                SELECT tag,name FROM mission_completions WHERE clan=? AND day=? ORDER BY name COLLATE NOCASE,tag
            """, (clan, mission["day"])).fetchall() if mission else []
            participants = missions.mission_progress(db, mission) if mission else []
            assignments = db.execute("""
                SELECT a.*, d.day IS NOT NULL AS opened, EXISTS (
                    SELECT 1 FROM participation_daily p WHERE p.clan=a.clan AND p.day=a.day AND p.war_observed=1
                ) AS war_ready FROM mission_delegations a
                LEFT JOIN mission_days d ON d.clan=a.clan AND d.day=a.day
                WHERE a.clan=? AND a.day>=? ORDER BY a.day
            """, (clan, today.isoformat())).fetchall()
        config = dict(saved) if saved else missions.DEFAULTS.copy()
        if not info["discord"] or config.get("discord_guild") != info["discord"]:
            config["discord_channel"] = None
        error = ""
        if request.method == "POST":
            channel = request.form.get("discord_channel", "").strip()
            enabled = request.form.get("enabled") == "1"
            channels = dict(telegram=bool(info["telegram"] and request.form.get("telegram") == "1"),
                            whatsapp=bool(info["wa_enabled"] and info["wa_group"] and app.config["BRIDGE_KEY"]
                                          and request.form.get("whatsapp") == "1"))
            try:
                goal = int(request.form.get("goal", ""))
                points = int(request.form.get("points", ""))
                if not (1 <= goal <= 50 and 1 <= points <= 50):
                    raise ValueError
            except ValueError:
                error = "Ingresá de 1 a 50 jugadores y de 1 a 50 puntos."
            if "mission_mode" in request.form:
                mode = request.form.get("mission_mode")
                fixed = request.form.get("mission_fixed") or None
                requested = set(request.form.getlist("mission_pool"))
                pool = [slug for slug in missions.TEMPLATES if slug in requested]
                choice = {"mode": mode, "fixed": fixed, "pool": pool}
                if not error:
                    if mode not in ("fixed", "random") or requested.difference(missions.TEMPLATES):
                        error = "Revisá el modo y las misiones seleccionadas."
                    elif (fixed and fixed not in missions.TEMPLATES) or (mode == "fixed" and not fixed):
                        error = "Elegí una misión del catálogo."
                    elif mode == "random" and not pool:
                        error = "Marcá al menos una misión para el sorteo."
            if not error and channel and channel != config["discord_channel"]:
                token = store.get_settings().get("discord_token")
                if not token or not info["discord"] or not re.fullmatch(r"[1-9][0-9]{16,19}", channel):
                    error = "Ingresá el ID de un canal de texto del servidor de Discord vinculado."
                else:
                    try:
                        selected = discord(token, "GET", f"/channels/{channel}")
                        if selected.get("guild_id") != info["discord"] or selected.get("type") not in (0, 5):
                            error = "El canal de texto debe pertenecer al servidor de Discord vinculado."
                    except Exception:
                        error = "El bot no pudo acceder a ese canal. Revisá sus permisos y el ID."
            if not error:
                with store.db(write=True) as db:
                    current = db.execute("SELECT discord FROM clans WHERE tag=?", (clan,)).fetchone()
                    if channel and (not current or current["discord"] != info["discord"]):
                        abort(409)
                    db.execute("INSERT OR REPLACE INTO mission_config VALUES (?,?,?,?,?,?,?,?)",
                               (clan, enabled, goal, points, channels["telegram"], channels["whatsapp"],
                                info["discord"] if channel else None, channel or None))
                    if "mission_mode" in request.form:
                        db.execute("""
                            INSERT INTO mission_selection(clan,mode,fixed,pool) VALUES (?,?,?,?)
                            ON CONFLICT(clan) DO UPDATE SET mode=excluded.mode, fixed=excluded.fixed, pool=excluded.pool
                        """, (clan, choice["mode"], choice["fixed"], json.dumps(choice["pool"])))
                    audit(db, "guardar misiones diarias", clan)
                flash("Configuración de misiones guardada.")
                return redirect(url_for("clan_missions", clan=clan, _anchor="configurar-mision"))
            config.update(enabled=enabled, discord_channel=channel, **channels)
            config.update({field: request.form.get(field, "") for field in ("goal", "points")})
        next_date = today + timedelta(days=1) if mission else today
        return render_template("missions.html", clan=info, config=config, mission=mission, completed_total=len(completed),
                               error=error, choice=choice, catalog=missions.TEMPLATES,
                               manager=manager, participants=participants, assignments=assignments, today=today.isoformat(), next_date=next_date.isoformat(),
                               can_launch=bool(info["permissions"].get("launch") and config["enabled"] and now.hour >= 8),
                               mission_requirements=missions.requirements_text, mission_steps=missions.instructions, wa=bool(app.config["BRIDGE_KEY"])), (400 if error else 200)

    @app.post("/clan/<clan>/misiones/delegacion")
    def mission_delegation(clan):
        action = request.form.get("action")
        if action not in ("schedule", "cancel", "launch"):
            abort(400)
        with store.db(write=True) as db:
            access = db.execute("""
                SELECT u.super, a.role FROM clans c JOIN users u ON u.id=? AND u.version=?
                LEFT JOIN access a ON a.clan=c.tag AND a.user_id=u.id WHERE c.tag=?
            """, (g.user["id"], g.user["version"], clan)).fetchone()
            manager = access and (access["super"] or access["role"] == "lider")
            if not manager and not (access and access["role"] == "sublider" and action == "launch"
                                    and web_profiles.permissions(db, clan, g.user["id"], access["role"]).get("launch")):
                abort(404)
            now = datetime.now(TZ)
            today = now.date().isoformat()
            if action == "schedule":
                slug = request.form.get("template")
                try:
                    day = date.fromisoformat(request.form.get("day", "")).isoformat()
                except ValueError:
                    abort(400, "Elegí una fecha válida.")
                if slug not in missions.TEMPLATES or day < today:
                    abort(400, "Elegí una misión del catálogo para hoy o una fecha futura.")
                if db.execute("SELECT 1 FROM mission_days WHERE clan=? AND day=?", (clan, day)).fetchone():
                    abort(409, "Ya se abrió la misión de esa fecha.")
                scheduled = db.execute("""
                    INSERT INTO mission_delegations(clan,day,template) VALUES (?,?,?)
                    ON CONFLICT(clan,day) DO NOTHING
                """, (clan, day, slug))
                if not scheduled.rowcount:
                    abort(409, "Ya hay una misión indicada para esa fecha. Cancelala si querés cambiarla.")
                audit(db, f"indicar misión diaria {slug} para {day}", clan)
                message = "Misión indicada. Ya aparece en el panel del sublíder."
            else:
                assignment = db.execute("""
                    SELECT a.*, d.day IS NOT NULL AS opened FROM mission_delegations a
                    LEFT JOIN mission_days d ON d.clan=a.clan AND d.day=a.day
                    WHERE a.clan=? AND a.id=?
                """, (clan, request.form.get("assignment"))).fetchone()
                if not assignment:
                    abort(404)
                if assignment["opened"] or assignment["day"] < today:
                    abort(409, "La misión ya se abrió o su fecha ya pasó.")
                detail = f"{assignment['template']} del {assignment['day']}"
                if action == "cancel":
                    db.execute("DELETE FROM mission_delegations WHERE id=?", (assignment["id"],))
                    audit(db, f"cancelar misión indicada {detail}", clan)
                    message = "Misión indicada cancelada."
                else:
                    if assignment["day"] != today or now.hour < 8:
                        abort(409, "Podés ejecutar la misión en la fecha indicada desde las 08:00, hora de Uruguay.")
                    config = db.execute(missions.CONFIG_QUERY + " AND c.tag=?", (clan,)).fetchone()
                    if not config:
                        abort(409, "El líder debe activar las misiones diarias del clan.")
                    opened = missions.open_mission(db, config, now.date(), delegation_id=assignment["id"])
                    if not opened:
                        abort(409, "Todavía falta registrar actividad de guerra para la misión de hoy.")
                    completed = missions.award(db, opened)
                    missions.notify(db, opened, config, completed, "apertura", "Misión del día", int(now.timestamp()))
                    audit(db, f"ejecutar misión indicada {detail}", clan)
                    message = "Misión abierta. Los avisos se enviarán a los canales configurados."
        flash(message)
        return redirect(url_for("clan_missions", clan=clan, _anchor="misiones-indicadas"))

    @app.route("/clan/<clan>/permisos", methods=["GET", "POST"])
    def clan_permissions(clan):
        info = can_access(clan, leader=True)
        if request.method == "POST":
            action = request.form.get("action")
            login = request.form.get("login", "").strip().lower()
            if action == "community":
                links = [request.form.get(key, "").strip() for key in ("discord", "telegram")]
                patterns = (r"https://(?:discord\.gg/|discord\.com/invite/)[A-Za-z0-9_-]+/?",
                            r"https://t\.me/(?:joinchat/|\+)?[A-Za-z0-9_-]+/?")
                if any(link and not re.fullmatch(pattern, link) for link, pattern in zip(links, patterns)):
                    flash("Usá enlaces válidos de invitación de Discord y Telegram.")
                else:
                    with store.db(write=True) as db:
                        db.execute("INSERT OR REPLACE INTO web_community VALUES (?,?,?)", (clan, *links))
                        audit(db, "Actualizó los enlaces de la comunidad", clan)
                    flash("Invitaciones guardadas.")
                return redirect(url_for("clan_permissions", clan=clan, _anchor="comunidad"))
            try:
                if action not in {"default", "player", "veteran", "inherit", "coleader", "revoke"}:
                    raise ValueError("Elegí una acción válida.")
                with store.db(write=True) as db:
                    actor = db.execute("SELECT version,super FROM users WHERE id=?", (g.user["id"],)).fetchone()
                    if not actor or actor["version"] != g.user["version"] or (not actor["super"] and not db.execute(
                        "SELECT 1 FROM access WHERE user_id=? AND clan=? AND role='lider'", (g.user["id"], clan)).fetchone()):
                        abort(403)
                    keys = web_profiles.PLAYER_KEYS
                    if action == "default":
                        web_profiles.save(db, clan, "players", {key: key in request.form for key in keys})
                        audit(db, "Cambió permisos generales de jugadores", clan)
                    else:
                        user = db.execute("""SELECT u.id,u.login,a.role FROM users u JOIN web_profiles p ON p.user_id=u.id
                            LEFT JOIN access a ON a.user_id=u.id AND a.clan=p.clan
                            WHERE u.login=? AND u.super=0 AND p.clan=? AND p.player IS NOT NULL AND p.blocked=0""",
                                          (login, clan)).fetchone()
                        if not user or user["role"] == "lider":
                            raise ValueError("Elegí un jugador registrado de tu clan que no sea líder.")
                        uid = user["id"]
                        if action in {"player", "veteran", "revoke", "coleader"}:
                            db.execute("DELETE FROM access WHERE clan=? AND user_id=? AND role='sublider'", (clan, uid))
                            db.execute("DELETE FROM web_veterans WHERE clan=? AND user_id=?", (clan, uid))
                        if action == "veteran":
                            db.execute("INSERT INTO web_veterans VALUES (?,?)", (clan, uid))
                            web_profiles.save(db, clan, f"vet:{uid}", {key: key in request.form for key in web_profiles.LABELS})
                        elif action == "coleader":
                            keys = web_profiles.LABELS
                            db.execute("INSERT OR REPLACE INTO access VALUES (?,?,'sublider')", (uid, clan))
                            web_profiles.save(db, clan, f"co:{uid}", {key: key in request.form for key in keys})
                        elif action == "revoke":
                            db.execute("DELETE FROM access WHERE clan=? AND user_id=? AND role='sublider'", (clan, uid))
                            db.execute("DELETE FROM web_permissions WHERE clan=? AND subject=?", (clan, f"co:{uid}"))
                        elif action == "inherit":
                            db.execute("DELETE FROM web_permissions WHERE clan=? AND subject=?", (clan, f"player:{uid}"))
                        else:
                            web_profiles.save(db, clan, f"player:{uid}", {key: key in request.form for key in keys})
                        db.execute("UPDATE users SET version=version+1 WHERE id=?", (uid,))
                        audit(db, f"Modificó permisos de {login} ({action})", clan)
                flash("Permisos actualizados.")
            except ValueError as error:
                flash(str(error))
            return redirect(url_for("clan_permissions", clan=clan, usuario=login))
        with store.db() as db:
            people = db.execute("""SELECT u.id,u.login,p.player, COALESCE(a.role, CASE WHEN v.user_id IS NOT NULL THEN 'veterano' END) AS role FROM users u JOIN web_profiles p ON p.user_id=u.id
                LEFT JOIN web_veterans v ON v.user_id=u.id AND v.clan=p.clan
                LEFT JOIN access a ON a.user_id=u.id AND a.clan=p.clan
                WHERE p.clan=? AND p.player IS NOT NULL AND p.blocked=0 AND u.super=0
                AND COALESCE(a.role,'')!='lider' ORDER BY u.login""", (clan,)).fetchall()
            selected = next((person for person in people if person["login"] == request.args.get("usuario")), people[0] if people else None)
            community = db.execute("SELECT * FROM web_community WHERE clan=?", (clan,)).fetchone()
            defaults = {**web_profiles.DEFAULT_PLAYER, **web_profiles.load(db, clan, "players")}
            player_permissions = web_profiles.permissions(db, clan, selected["id"], None) if selected else {}
            co_permissions = web_profiles.permissions(db, clan, selected["id"], "sublider") if selected else {}
        return render_template("permissions.html", clan=info, people=people, selected=selected, defaults=defaults, community=community,
                               player_permissions=player_permissions, co_permissions=co_permissions,
                               veteran_permissions=web_profiles.load_for_veteran(store, clan, selected),
                               labels=web_profiles.LABELS, player_keys=web_profiles.PLAYER_KEYS)

    @app.get("/clan/<clan>/registro")
    def clan_audit(clan):
        info = can_access(clan, permission="audit")
        day = request.args.get("fecha", "")
        actor = request.args.get("usuario", "").strip()[:80]
        role = request.args.get("rol", "")
        roles = {"super": "Superadmin", "lider": "Líder", "sublider": "Co‑líder", "jugador": "Jugador", "sin-rol": "Sin rol registrado"}
        params = [clan]
        conditions = ["clan=?"]
        if not g.user["super"]:
            roles.pop("super")
            conditions.append("COALESCE(actor_role,'')!='super'")
        if day:
            try:
                chosen = date.fromisoformat(day)
                bounds = (midnight(chosen), midnight(chosen + timedelta(days=1)))
            except (ValueError, OverflowError):
                abort(400)
            conditions.append("at>=? AND at<?")
            params.extend(bounds)
        if actor:
            conditions.append("instr(lower(actor),lower(?))>0")
            params.append(actor)
        if role in roles:
            conditions.append("COALESCE(actor_role,'sin-rol')=?")
            params.append(role)
        with store.db() as db:
            rows = db.execute("SELECT * FROM audit WHERE " + " AND ".join(conditions) +
                              " ORDER BY id DESC LIMIT 200", params).fetchall()
        log = [dict(row, timestamp=datetime.fromtimestamp(row["at"], TZ).strftime("%d/%m/%Y %H:%M")) for row in rows]
        return render_template("audit.html", clan=info, log=log, day=day, actor=actor, role=role, roles=roles)

    @app.route("/clan/<clan>/premios", methods=["GET", "POST"])
    def clan_rewards(clan):
        info = can_access(clan, permission="alerts")
        now = datetime.now(TZ)
        today = now.date()
        cutoff = None
        message = None
        error = None
        choice = request.form.get("id", 0, type=int) if request.method == "POST" else request.args.get("id", 0, type=int)
        with store.db() as db:
            rules = rewards.configurations(db, clan)
        rule = next((item for item in rules if item["id"] == choice), None)
        if choice and not rule:
            abort(404)
        config = rewards.linked_config(rule, info) if rule else dict(rewards.DEFAULTS)
        if request.method == "POST":
            try:
                action = request.form.get("action")
                if action not in {"save", "preview", "publish"}:
                    abort(400)
                config = rewards.validated(request.form)
                if action == "save":
                    settings = store.get_settings()
                    if config["discord"]:
                        if not info["discord"] or not settings.get("discord_token"):
                            raise ValueError("Vinculá Discord antes de elegir un canal.")
                        channel = discord(settings["discord_token"], "GET", f"/channels/{config['discord']}")
                        if channel.get("guild_id") != info["discord"] or channel.get("type") not in (0, 5):
                            raise ValueError("El canal debe ser un canal de texto del servidor vinculado al clan.")
                    if (config["telegram"] and not info["telegram"] or config["whatsapp"] and
                            (not app.config["BRIDGE_KEY"] or not reports.binding(info, "whatsapp")[0])):
                        raise ValueError("Vinculá los destinos seleccionados antes de guardar.")
                    config.update(discord_binding=info["discord"], telegram_binding=info["telegram"],
                                  whatsapp_binding=list(reports.binding(info, "whatsapp")))
                    with store.db(write=True) as db:
                        payload = json.dumps(config, ensure_ascii=False)
                        if choice:
                            db.execute("UPDATE reward_rules SET settings=? WHERE id=? AND clan=?", (payload, choice, clan))
                        else:
                            choice = db.execute("INSERT INTO reward_rules(clan,settings) VALUES (?,?)", (clan, payload)).lastrowid
                        audit(db, f"Guardó el premio {config['title']}", clan)
                    flash("Premio guardado.")
                    return redirect(url_for("clan_rewards", clan=clan, id=choice))
                raw_cutoff = request.form.get("cutoff")
                if action == "publish":
                    if not rule:
                        raise ValueError("Guardá el premio antes de publicarlo.")
                    config = rewards.linked_config(rule, info)
                cutoff = date.fromisoformat(raw_cutoff) if raw_cutoff else reports.latest_close(today, config["metric"])
                if not oldest_day(today) <= cutoff < today:
                    raise ValueError("Elegí un período cerrado dentro del historial disponible.")
                if period_start(config["metric"], cutoff + timedelta(days=1)) != cutoff + timedelta(days=1):
                    raise ValueError("La fecha de corte debe ser el último día de la semana o del mes elegido.")
                if action == "preview":
                    with store.db() as db:
                        message, _ = rewards.preview(db, info, config, cutoff, today)
                else:
                    with store.db(write=True) as db:
                        current = next((item for item in rewards.configurations(db, clan) if item["id"] == choice), None)
                        if current != rule:
                            raise ValueError("El premio cambió. Volvé a abrirlo antes de publicar.")
                        result = rewards.enqueue(db, info, rule, cutoff, today, int(now.timestamp()))
                        if result == "queued":
                            audit(db, f"Publicó el premio {rule['title']} con corte {cutoff.isoformat()}", clan)
                    flash({"queued": "Premio en cola para los canales elegidos.", "duplicate": "Ese período ya tiene un anuncio registrado.",
                           "empty": "Nadie alcanzó el mínimo de este premio.", "no-destination": "Guardá al menos un canal vinculado.",
                           "too-long": "El mensaje supera el máximo de 1850 caracteres."}[result])
                    return redirect(url_for("clan_rewards", clan=clan, id=choice))
            except ValueError as exc:
                error = str(exc)
            except requests.RequestException:
                error = "No pude verificar el canal de Discord. Revisá el canal y la conexión del bot."
        with store.db() as db:
            recent = db.execute("""SELECT r.cutoff,r.winners,
                (SELECT COUNT(*) FROM report_outbox o WHERE o.clan=p.clan AND o.kind='reward'
                 AND o.cycle=(p.id || ':' || r.cutoff) AND o.sent=1) AS delivered
                FROM reward_runs r JOIN reward_rules p ON p.id=r.rule WHERE p.clan=? AND p.id=?
                ORDER BY r.cutoff DESC LIMIT 18""", (clan, choice)).fetchall()
        discord_targets = []
        token = store.get_settings().get("discord_token")
        if info["discord"] and token:
            try:
                discord_targets = sorted(
                    (channel for channel in discord(token, "GET", f"/guilds/{info['discord']}/channels")
                     if channel.get("type") in (0, 5)),
                    key=lambda channel: channel["name"].casefold())
            except (ValueError, requests.RequestException):
                pass
        return render_template("rewards.html", clan=info, rules=rules, choice=choice, config=config,
                               rankings=rewards.RANKINGS, cutoff=cutoff, today=today, oldest=oldest_day(today),
                               message=message, error=error, recent=recent, discord_targets=discord_targets,
                               wa_ready=bool(app.config["BRIDGE_KEY"] and reports.binding(info, "whatsapp")[0]))

    @app.route("/clan/<clan>/avisos", methods=["GET", "POST"])
    def clan_reports(clan):
        info = can_access(clan, permission="alerts")
        settings = store.get_settings()
        wa = bool(app.config["BRIDGE_KEY"] and info["wa_enabled"] and info["wa_group"])
        today = datetime.now(TZ).date()
        with store.db() as db:
            config = reports.preferences(db, info)
            recent = db.execute("""
                SELECT kind,platform,sent,expires FROM report_outbox
                WHERE clan=? ORDER BY id DESC LIMIT 18
            """, (clan,)).fetchall()
        error = ""
        day = today
        include_rankings = bool(config["metrics"])
        if request.method == "POST":
            action = request.form.get("action")
            if action not in {"save", "publish"}:
                abort(400)
            inactivity = request.form.get("inactivity", "").strip()
            if "inactivity_controls" in request.form and request.form.get("inactive_discord") != "1":
                inactivity = ""
            include_rankings = "ranking_controls" not in request.form or request.form.get("include_rankings") == "1"
            selected = set(request.form.getlist("metrics"))
            config = dict(metrics=[metric for metric in METRICS if include_rankings and metric in selected],
                          automatic=include_rankings and request.form.get("automatic") == "1",
                          discord=request.form.get("discord", "").strip(),
                          telegram=bool(info["telegram"] and request.form.get("telegram") == "1"),
                          whatsapp=bool(wa and request.form.get("whatsapp") == "1"),
                          inactivity=inactivity,
                          inactive_telegram=bool(info["telegram"] and request.form.get("inactive_telegram") == "1"),
                          inactive_whatsapp=bool(wa and request.form.get("inactive_whatsapp") == "1"),
                          inactive_days=request.form.get("inactive_days", "7"))
            try:
                config["inactive_days"] = int(config["inactive_days"])
                if not 1 <= config["inactive_days"] <= 90:
                    raise ValueError
                day = date.fromisoformat(request.form.get("day") or today.isoformat())
                if not oldest_day(today) <= day <= today:
                    raise ValueError
            except ValueError:
                error = "Elegí una fecha de corte disponible y un umbral de inactividad entre 1 y 90 días."
            if not error and request.form.get("inactive_discord") == "1" and not inactivity:
                error = "Indicá el canal privado para habilitar los avisos de inactividad en Discord."
            token = settings.get("discord_token")
            for key in ("discord", "inactivity"):
                channel_id = config[key]
                if error or not channel_id:
                    continue
                try:
                    if not token or not info["discord"] or not re.fullmatch(r"[1-9][0-9]{15,21}", channel_id):
                        raise ValueError
                    target = discord(token, "GET", f"/channels/{channel_id}")
                    if not isinstance(target, dict) or target.get("guild_id") != info["discord"] or target.get("type") not in (0, 5):
                        raise ValueError
                    if key == "inactivity" and not private_text_channel(target, info["discord"]):
                        error = "Elegí un canal de administración privado, oculto para @everyone."
                except (ValueError, requests.RequestException):
                    error = "No pude acceder al canal. Revisá el ID y los permisos del servidor vinculado."
            targets = reports.destinations(info, config)
            if not error and (action == "publish" or config["automatic"]) and not (config["metrics"] and targets):
                error = "Elegí al menos un ranking y un destino."
            if not error and config["automatic"] and not reports.PERIOD_METRICS.intersection(config["metrics"]):
                error = "Elegí un ranking semanal o mensual para los avisos automáticos."
            if not error:
                now = int(time.time())
                with store.db(write=True) as db:
                    current = db.execute("SELECT * FROM clans WHERE tag=?", (clan,)).fetchone()
                    if not current or any(reports.binding(current, p) != reports.binding(info, p)
                                          for p in ("discord", "telegram", "whatsapp")):
                        abort(409)
                    if action == "save":
                        reports.save(db, current, config)
                    cycle = "manual:" + secrets.token_urlsafe(12)
                    queued = sum(reports.publish(db, current, config, metric, day, now, cycle, origin=settings.get("public_url"))
                                 for metric in config["metrics"]) if action == "publish" else 0
                    audit(db, "publicar rankings" if action == "publish" else "guardar avisos del clan", clan)
                flash((f"Publicación solicitada para {queued} rankings con resultados." if queued else
                       "Los rankings elegidos todavía no tienen resultados para esa fecha.") if action == "publish" else
                      "Configuración de avisos guardada.")
                return redirect(url_for("clan_reports", clan=clan))
        return render_template("clan_reports.html", clan=info, config=config, metrics={key: value[0] for key, value in METRICS.items()},
                               recent=recent, wa=wa, today=today, oldest=oldest_day(today), cut=day,
                               now=int(time.time()), error=error, include_rankings=include_rankings), (400 if error else 200)

    @app.route("/clan/<clan>/canales", methods=["GET", "POST"])
    def channels(clan):
        info = can_access(clan, leader=True)
        cfg = store.get_settings()
        code = None
        platform = None
        if request.method == "POST":
            action = request.form.get("action", "")
            platform = request.form.get("platform", "")
            if platform == "whatsapp" and action == "managed-settings":
                upload = request.files.get("group_photo")
                photo = upload.stream.read(wa_group_management.PHOTO_LIMIT + 1) if upload and upload.filename else None
                try:
                    with store.db(write=True) as db:
                        wa_group_management.settings(db, clan, request.form.get("group_description", ""), photo)
                        audit(db, "Actualizó la foto o descripción del grupo de WhatsApp", clan)
                    flash("Configuración del grupo guardada.")
                except ValueError as exc:
                    flash(str(exc))
                return redirect(url_for("channels", clan=clan, _anchor="whatsapp"))
            with store.db(write=True) as db:
                if platform in ("discord", "telegram") and action == "link":
                    code = secrets.token_urlsafe(21)
                    db.execute("DELETE FROM links WHERE clan=? AND platform=?", (clan, platform))
                    db.execute("INSERT INTO links VALUES (?,?,?,?)",
                               (hashlib.sha256(code.encode()).hexdigest(), clan, platform, int(time.time()) + 900))
                elif platform in ("discord", "telegram") and action == "unlink":
                    db.execute(f"UPDATE clans SET {platform}=NULL WHERE tag=?", (clan,))
                    if platform == "discord":
                        db.execute("UPDATE mission_config SET discord_guild=NULL, discord_channel=NULL WHERE clan=?", (clan,))
                    else:
                        db.execute("UPDATE mission_config SET telegram=0 WHERE clan=?", (clan,))
                    db.execute("DELETE FROM links WHERE clan=? AND platform=?", (clan, platform))
                elif platform in ("discord", "telegram") and action == "remove-player":
                    try:
                        selected_player = tag(request.form.get("player"))
                    except ValueError:
                        abort(400)
                    db.execute("DELETE FROM player_verified WHERE platform=? AND clan=? AND player=?",
                               (platform, clan, selected_player))
                    flash("Registro de jugador eliminado.")
                elif platform == "whatsapp" and action == "suggestions":
                    try:
                        number = suggestions.phone_number(request.form.get("suggestions_phone", "").strip())
                    except ValueError as error:
                        flash(str(error))
                        return redirect(url_for("channels", clan=clan, _anchor="sugerencias"))
                    if number != suggestions.owner_phone(store, db, clan):
                        db.execute("DELETE FROM clan_suggestions WHERE clan=?", (clan,))
                        if number:
                            db.execute("INSERT INTO clan_suggestions VALUES (?,?)",
                                       (clan, store.crypto.encrypt(number.encode())))
                        db.execute("UPDATE suggestion_outbox SET sent=-1 WHERE clan=? AND sent=0", (clan,))
                    flash("Destino de sugerencias actualizado.")
                    audit(db, "whatsapp sugerencias", clan)
                    return redirect(url_for("channels", clan=clan, _anchor="sugerencias"))
                elif platform == "whatsapp" and action == "rules":
                    rules = request.form.get("rules", "").strip()
                    if len(rules) > 3000:
                        flash("Las normativas admiten hasta 3000 caracteres.")
                        return redirect(url_for("channels", clan=clan, _anchor="normativas"))
                    db.execute("INSERT OR REPLACE INTO clan_rules VALUES (?,?)", (clan, rules))
                    flash("Normativas guardadas.")
                elif platform == "whatsapp" and action == "invite":
                    invite = request.form.get("invite", "").strip().partition("?")[0].rstrip("/")
                    selected = db.execute("SELECT wa_group FROM clans WHERE tag=?", (clan,)).fetchone()["wa_group"]
                    if not selected or (invite and not re.fullmatch(r"https://chat\.whatsapp\.com/[A-Za-z0-9_-]{8,64}", invite)):
                        flash("Primero seleccioná el grupo y pegá su enlace de invitación de WhatsApp.")
                        return redirect(url_for("channels", clan=clan, _anchor="normativas"))
                    if invite:
                        db.execute("INSERT OR REPLACE INTO wa_invites VALUES (?,?,?)", (clan, selected, invite))
                    else:
                        db.execute("DELETE FROM wa_invites WHERE clan=?", (clan,))
                    flash("Enlace del grupo actualizado.")
                elif platform == "whatsapp" and action == "admission":
                    selected = db.execute("SELECT wa_group FROM clans WHERE tag=?", (clan,)).fetchone()["wa_group"]
                    if not selected:
                        abort(400)
                    if request.form.get("direct_add") == "1":
                        db.execute("INSERT OR REPLACE INTO wa_group_admission VALUES (?,?)", (clan, selected))
                    else:
                        db.execute("DELETE FROM wa_group_admission WHERE clan=?", (clan,))
                    flash("Ingreso al grupo actualizado.")
                elif platform == "whatsapp" and action == "remove-player":
                    selected_player = request.form.get("player")
                    db.execute("DELETE FROM wa_players WHERE clan=? AND player=?", (clan, selected_player))
                    db.execute("DELETE FROM player_verified WHERE platform='whatsapp' AND clan=? AND player=?",
                               (clan, selected_player))
                    flash("Vínculo de WhatsApp eliminado.")
                elif platform == "whatsapp" and action in ("enable", "disable", "group"):
                    if not app.config["BRIDGE_KEY"]:
                        abort(503)
                    if action == "enable":
                        changed = db.execute("UPDATE clans SET wa_enabled=1 WHERE tag=? AND wa_enabled=0", (clan,)).rowcount
                    elif action == "disable":
                        db.execute("UPDATE clans SET wa_enabled=0,wa_group=NULL,wa_generation=wa_generation+1 WHERE tag=?", (clan,))
                        db.execute("DELETE FROM wa_state WHERE clan=?", (clan,))
                        db.execute("UPDATE mission_config SET whatsapp=0 WHERE clan=?", (clan,))
                        db.execute("DELETE FROM wa_group_admission WHERE clan=?", (clan,))
                        db.execute("DELETE FROM wa_invites WHERE clan=?", (clan,))
                    else:
                        group = request.form.get("group", "")
                        state = db.execute("SELECT groups FROM wa_state WHERE clan=? AND generation=? AND state='conectado'",
                                           (clan, info["wa_generation"])).fetchone()
                        if not state or group not in {item["id"] for item in json.loads(state["groups"])}:
                            abort(400)
                        if db.execute("SELECT 1 FROM clans WHERE wa_group=? AND tag!=?", (group, clan)).fetchone():
                            flash("Ese grupo de WhatsApp pertenece a otro clan.")
                            return redirect(url_for("channels", clan=clan))
                        db.execute("UPDATE mission_config SET whatsapp=0 WHERE clan=? AND EXISTS("
                                   "SELECT 1 FROM clans WHERE tag=? AND wa_group IS NOT ?)", (clan, clan, group))
                        db.execute("UPDATE clans SET wa_group=? WHERE tag=?", (group, clan))
                        db.execute("DELETE FROM wa_invites WHERE clan=? AND group_id!=?", (clan, group))
                        db.execute("DELETE FROM wa_group_admission WHERE clan=? AND group_id!=?", (clan, group))
                else:
                    abort(400)
                if action != "enable" or changed:
                    audit(db, f"{platform} {action}", clan)
            if (platform == "whatsapp" and action == "enable"
                    and request.accept_mimetypes.best == "application/json"):
                return "", 204
            if code is None:
                return redirect(url_for("channels", clan=clan, _anchor="normativas" if action in ("rules", "invite", "remove-player", "admission") else None))
        discord_mode = request.args.get("discord_vista", "ranking")
        discord_modes = {"ranking": "Rankings y mazos", "mission": "Misiones", "audit": "Registro del clan"}
        if discord_mode not in discord_modes:
            discord_mode = "ranking"
        preview_metrics = {"copas-semanal": "Evento de copas", "rio-semanal": "Batallas del río",
                           "participacion-semanal": "Participación"}
        discord_metric = request.args.get("discord_ranking", "copas-semanal")
        if discord_metric not in preview_metrics:
            discord_metric = "copas-semanal"
        wa_metric = request.args.get("wa_ranking", "copas-semanal")
        if wa_metric not in ("copas-semanal", "rio-semanal"):
            wa_metric = "copas-semanal"
        preview_day = datetime.now(TZ).date()
        with store.db() as db:
            rules = db.execute("SELECT rules FROM clan_rules WHERE clan=?", (clan,)).fetchone()
            wa_invite = db.execute("SELECT url FROM wa_invites WHERE clan=? AND group_id=?",
                                   (clan, info["wa_group"])).fetchone()
            admission = db.execute("SELECT 1 FROM wa_group_admission WHERE clan=? AND group_id=?",
                                   (clan, info["wa_group"])).fetchone()
            players = db.execute("""
                SELECT p.player,m.name,m.present FROM wa_players p LEFT JOIN members m
                  ON m.clan=p.clan AND m.tag=p.player WHERE p.clan=? ORDER BY m.name,p.player
            """, (clan,)).fetchall()
            verified_players = db.execute("""
                SELECT v.platform,v.player,m.name FROM player_verified v LEFT JOIN members m
                  ON m.clan=v.clan AND m.tag=v.player
                WHERE v.clan=? AND v.platform IN ('discord','telegram') ORDER BY v.platform,m.name,v.player
            """, (clan,)).fetchall()
            suggestion_phone = suggestions.owner_phone(store, db, clan)
            roster = db.execute("SELECT tag,name FROM members WHERE clan=? AND present=1 ORDER BY name COLLATE NOCASE,tag",
                                (clan,)).fetchall()
            selected_player = next((item for item in roster if item["tag"] == request.args.get("discord_jugador")),
                                   roster[0] if roster else None)
            discord_decks, discord_example = [], None
            if discord_mode == "ranking" and selected_player:
                player_decks = [dict(selected_player)]
                add_podium_decks(db, clan, discord_metric, preview_day, player_decks)
                discord_decks = player_decks[0]["podium_decks"]
            elif discord_mode == "mission":
                mission = db.execute("SELECT * FROM mission_days WHERE clan=? AND day=?",
                                     (clan, preview_day.isoformat())).fetchone()
                if mission and mission["template"] in missions.TEMPLATES:
                    completed = db.execute("SELECT tag,name FROM mission_completions WHERE clan=? AND day=? "
                                           "ORDER BY name COLLATE NOCASE,tag", (clan, preview_day.isoformat())).fetchall()
                    discord_example = missions.announcement(mission, completed, "Misión del día")
            elif discord_mode == "audit":
                last = db.execute("SELECT action,actor,actor_role,at FROM audit WHERE clan=? AND "
                                  "(? OR COALESCE(actor_role,'')!='super') ORDER BY id DESC LIMIT 1",
                                  (clan, bool(g.user["super"]))).fetchone()
                if last:
                    when = datetime.fromtimestamp(last["at"], TZ)
                    discord_example = f"{last['action']}\n{last['actor']} · {when:%d/%m/%Y %H:%M}"
            podium = get_ranking(db, clan, wa_metric, preview_day, preview_day)[:3]
            add_podium_decks(db, clan, wa_metric, preview_day, podium)
            for entry in podium:
                deck = next(iter(entry["podium_decks"]), None)
                entry["principal"] = deck
                entry["copy_url"] = game_deck_url(deck["cards"]) if deck else None
        invites = invite_urls(cfg, telegram_code=code if platform == "telegram" and code else "lobby")
        with store.db() as db:
            managed = db.execute("SELECT description,group_id FROM wa_managed_groups WHERE clan=?", (clan,)).fetchone()
        return render_template("channels.html", managed=managed, clan=info, invite=invites["discord"], tg_target=invites["telegram"],
                               code=code, platform=platform, suggestion_phone=suggestion_phone,
                               discord_mode=discord_mode, discord_modes=discord_modes, preview_metrics=preview_metrics,
                               discord_metric=discord_metric, selected_player=selected_player, roster=roster,
                               discord_decks=discord_decks, discord_example=discord_example, wa_metric=wa_metric, podium=podium,
                               wa=bool(app.config["BRIDGE_KEY"]), verified_players=verified_players, rules=rules["rules"] if rules else "", wa_players=players, automatic_admission=bool(admission), wa_invite=wa_invite["url"] if wa_invite else "")

    @app.get("/clan/<clan>/whatsapp")
    def whatsapp_status(clan):
        info = can_access(clan, leader=True)
        now = int(time.time())
        with store.db() as db:
            row = db.execute("SELECT * FROM wa_state WHERE clan=? AND generation=? AND updated>=?",
                             (clan, info["wa_generation"], now - 45)).fetchone()
        return {"state": row["state"] if row else "esperando al puente",
                "qr": store.crypto.decrypt(row["qr"]).decode() if row and row["qr"] else None,
                "groups": json.loads(row["groups"]) if row else [], "selected": info["wa_group"]}

    @app.post("/integraciones/discord")
    def discord_hook():
        cfg = store.get_settings()
        try:
            stamp = request.headers.get("X-Signature-Timestamp", "")
            sig = bytes.fromhex(request.headers.get("X-Signature-Ed25519", ""))
            if abs(time.time() - int(stamp)) > 300:
                abort(401)
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(cfg.get("discord_key", ""))).verify(
                sig, stamp.encode() + request.get_data())
        except (ValueError, InvalidSignature):
            abort(401)
        data = request.get_json()
        if data.get("type") == 1:
            return {"type": 1}
        if data.get("type") != 2 or data.get("application_id") != cfg.get("discord_app"):
            abort(400)
        return discord_interaction(store, data, cfg)

    @app.post("/integraciones/telegram")
    def telegram_hook():
        if not hmac.compare_digest(request.headers.get("X-Telegram-Bot-Api-Secret-Token", ""), tg_secret):
            abort(401)
        cfg = store.get_settings()
        token = cfg.get("telegram_token")
        msg = request.get_json().get("message") or {}
        chat = msg.get("chat") or {}
        message = msg.get("text", "").strip()
        direct = chat.get("type") == "private"
        if not token or chat.get("type") not in ("group", "supergroup", "private"):
            return {"ok": True}
        if not message:
            return {"ok": True}
        command, *parts = message.split(maxsplit=1)
        payload = parts[0] if parts else ""
        name, _, target = command.partition("@")
        if message.startswith("/") and target and target.lower() != cfg.get("telegram_name", "").lower():
            return {"ok": True}
        group = str(chat["id"])
        verification = name.lstrip("/").lower() if name.startswith("/") else ""
        feedback = (suggestions.parse(payload, verification) if verification
                    else suggestions.parse(message) if direct else None)
        if feedback is not None:
            sender = msg.get("from") or {}
            if sender.get("is_bot") or type(sender.get("id")) is not int:
                return {"ok": True}
            if not direct:
                answer = suggestions.GROUP_HELP
            elif not all(feedback):
                answer = suggestions.help_text("/")
            else:
                actor = player_verification.actor_id(store, "telegram", sender["id"])
                clan, player = suggestions.player_clan(store, "telegram", actor)
                event = msg.get("message_id")
                answer = suggestions.submit(store, "telegram", actor, event, *feedback, clan=clan, player=player)
            return {"method": "sendMessage", "chat_id": group, "text": answer}
        if not verification:
            return {"ok": True}
        if verification in player_verification.VERIFY_COMMANDS:
            return {"method": "sendMessage", "chat_id": group, "text": player_verification.web_registration(store)}
        if direct:
            if name.lower() in ("/start", "/ayuda"):
                return {"method": "sendMessage", "chat_id": group,
                        "text": "Usá /registrar para abrir Crear cuenta en ClashBot. Usá /sugerencias_bot para hacer una sugerencia."}
            return {"ok": True}
        linking = name in ("/start", "/vincular") and payload and payload != "lobby"
        if linking:
            sender = (msg.get("from") or {}).get("id")
            administrators = telegram(token, "getChatAdministrators", {"chat_id": group})
            if sender in {a["user"]["id"] for a in administrators}:
                answer = link_clan(store, payload.strip(), "telegram", group)
            else:
                answer = "Solo un administrador del grupo puede vincularlo."
        else:
            clan = registered_clan(store, "telegram", group)
            if name.lower() == "/preguntar":
                sender = msg.get("from") or {}
                if not clan:
                    answer = "Este grupo todavía no está vinculado a un clan."
                elif msg.get("sender_chat") or sender.get("is_bot") or not isinstance(sender.get("id"), int):
                    answer = "Usá tu cuenta personal de Telegram para consultar con IA."
                else:
                    message_id = msg.get("message_id")
                    event = f"{group}:{message_id}" if isinstance(message_id, int) else None
                    username = sender.get("username") or ""
                    label = "@" + username if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{2,31}", username) else ""
                    answer = clan_ai.ask(store, app.secret_key, clan, "telegram", sender["id"], event, payload, label=label)
            else:
                answer = command_reply(store, clan, message, platform="telegram")
                if name.lower() == "/ayuda" and clan and clan_ai.enabled(store, clan):
                    answer += "\n💬 <b>/preguntar tu pregunta</b> — Consultá en lenguaje natural"
        if answer:
            response = {"method": "sendMessage", "chat_id": group, "text": answer,
                        "link_preview_options": {"is_disabled": True}}
            if not linking:
                response["parse_mode"] = "HTML"
            return response
        return {"ok": True}

    def bridge_auth():
        key = app.config["BRIDGE_KEY"]
        if not key or len(key) < 32 or not hmac.compare_digest(request.headers.get("Authorization", ""), f"Bearer {key}"):
            abort(401)

    wa_group_management.register(app, store, bridge_auth)

    @app.get("/integraciones/whatsapp/sesiones")
    def bridge_desired():
        bridge_auth()
        with store.db() as db:
            return jsonify([dict(row) for row in db.execute("SELECT tag,wa_group,wa_generation FROM clans WHERE wa_enabled=1")])

    @app.post("/integraciones/whatsapp/estado")
    def bridge_status():
        bridge_auth()
        body = request.get_json()
        state, qr, groups = body.get("state"), body.get("qr"), body.get("groups", [])
        if state not in {"conectando", "qr", "conectado", "desconectado"}:
            abort(400)
        if qr and not re.fullmatch(r"data:image/png;base64,[A-Za-z0-9+/=]{10,40000}", qr):
            abort(400)
        groups = [{"id": item["id"], "name": str(item["name"])[:160]} for item in groups[:500]
                  if re.fullmatch(r"[0-9-]+@g\.us", item["id"])]
        with store.db(write=True) as db:
            row = db.execute("SELECT 1 FROM clans WHERE tag=? AND wa_enabled=1 AND wa_generation=?",
                             (body.get("clan"), body.get("generation"))).fetchone()
            if not row:
                abort(409)
            db.execute("INSERT OR REPLACE INTO wa_state VALUES (?,?,?,?,?,?)",
                       (body["clan"], body["generation"], state, store.crypto.encrypt(qr.encode()) if state == "qr" and qr else None, json.dumps(groups), int(time.time())))
        return {"ok": True}

    @app.post("/integraciones/whatsapp/misiones")
    def bridge_missions():
        return bridge_outbox(missions)

    @app.post("/integraciones/whatsapp/avisos")
    def bridge_reports():
        return bridge_outbox(reports)

    @app.post("/integraciones/whatsapp/sugerencias")
    def bridge_suggestions():
        return bridge_outbox(suggestions)

    def bridge_outbox(outbox):
        bridge_auth()
        body = request.get_json()
        if not isinstance(body, dict):
            abort(400)
        clan, generation = body.get("clan"), body.get("generation")
        try:
            clan = tag(clan)
        except ValueError:
            abort(400)
        if type(generation) is not int:
            abort(400)
        with store.db() as db:
            active = db.execute("SELECT 1 FROM clans WHERE tag=? AND wa_enabled=1 AND wa_generation=?",
                                (clan, generation)).fetchone()
        if not active:
            abort(409)
        if "id" in body:
            job_id, lease, success = body["id"], body.get("lease"), body.get("success")
            if type(job_id) is not int or not isinstance(lease, str) or type(success) is not bool:
                abort(400)
            outbox.finish(store, job_id, lease, success, clan=clan, platform="whatsapp")
            return {"ok": True}
        job = outbox.claim(store, ("whatsapp",), clan=clan, generation=generation)
        return {"job": {key: job[key] for key in ("id", "lease", "destination", "body", "mention") if key in job}
                if job else None}

    @app.post("/integraciones/whatsapp/comando")
    def bridge_command():
        bridge_auth()
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400)
        with store.db() as db:
            row = db.execute("SELECT tag,name,updated,wa_group FROM clans WHERE tag=? AND wa_enabled=1 AND wa_generation=?",
                             (data.get("clan"), data.get("generation"))).fetchone()
        group = data.get("group")
        if not row or (group is not None and (not group or group != row["wa_group"])):
            abort(404)
        answer = whatsapp_reply(store, row, data, app.secret_key, whatsapp_chats)
        return answer if isinstance(answer, dict) else {"reply": answer}

    return app
