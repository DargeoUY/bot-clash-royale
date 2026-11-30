"""Clan schedules and public, read-only tournament standings."""
import sqlite3
import time

from flask import abort, flash, g, redirect, render_template, request, url_for

from . import tournaments


def register(app, store, can_access, audit):
    @app.route("/clan/<clan>/torneos", methods=["GET", "POST"])
    def clan_tournaments(clan):
        info = can_access(clan)
        manage = g.user["super"] or info["role"] == "lider"
        origin = store.get_settings().get("public_url")
        if request.method == "POST":
            if not manage:
                abort(403)
            action = request.form.get("action")
            try:
                with store.db(write=True) as db:
                    if action == "schedule":
                        tag, title, starts, ends, zone = tournaments.schedule(request.form)
                        db.execute("""INSERT INTO tournaments(clan,tag,title,starts,ends,zone,guild,next_poll)
                            VALUES (?,?,?,?,?,?,?,?)""", (clan, tag, title, starts, ends, zone,
                                                            info["discord"] if request.form.get("discord") else None, starts))
                        audit(db, f"Programó el seguimiento del torneo {tag}", clan)
                        flash("Seguimiento programado.")
                    elif action in {"share", "revoke", "cancel"}:
                        identity = request.form.get("id", type=int)
                        row = db.execute("SELECT * FROM tournaments WHERE id=? AND clan=?", (identity, clan)).fetchone()
                        if not row:
                            abort(404)
                        if action == "share":
                            if not origin:
                                raise ValueError("Configurá la URL pública de ClashBot para generar el enlace.")
                            tournaments.share(db, clan, identity)
                        elif action == "revoke":
                            db.execute("UPDATE tournaments SET slug=NULL WHERE id=?", (identity,))
                        else:
                            db.execute("UPDATE tournaments SET complete=1 WHERE id=?", (identity,))
                        audit(db, f"Torneo {row['tag']}: " + {"share": "habilitó el enlace público",
                              "revoke": "retiró el enlace público", "cancel": "detuvo el seguimiento"}[action], clan)
                    else:
                        abort(400)
            except sqlite3.IntegrityError:
                flash("Ese tag ya tiene un seguimiento en este clan.")
            except ValueError as exc:
                flash(str(exc))
            else:
                return redirect(url_for("clan_tournaments", clan=clan))
        with store.db() as db:
            rows = db.execute("SELECT * FROM tournaments WHERE clan=? ORDER BY starts DESC", (clan,)).fetchall()
        entries = [tournaments.prepare(row) for row in rows]
        return render_template("tournaments.html", clan=info, entries=entries, manage=manage,
                               origin=origin, share_url=tournaments.public_url)

    @app.get("/torneos/<slug>")
    def public_tournament(slug):
        if len(slug) != 24:
            abort(404)
        with store.db() as db:
            row = db.execute("SELECT * FROM tournaments WHERE slug=?", (slug,)).fetchone()
        if not row:
            abort(404)
        event = tournaments.prepare(row)
        refresh = None if event["complete"] else max(5, min(15, event["ends"] - int(time.time())))
        return render_template("tournament_public.html", event=event, refresh=refresh)
