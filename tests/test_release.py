import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch
from urllib.parse import quote

from royale import account_security, clan_trends, reports, rewards, tournament_discord, tournaments
from royale.platforms import deck_interaction
from royale.rankings import TZ, command_reply, midnight
from royale.web import create_app

CLAN = "#28P8RQUY"
OTHER = "#2GRYUPJ"
PLAYER = "#2VVQYPG"
PASSWORD = "prueba-local-2026"


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.dict(os.environ, BOOTSTRAP_ADMIN="admin", BOOTSTRAP_PASSWORD=PASSWORD):
            self.app = create_app(dict(TESTING=True, SECRET_KEY="local-test-" * 5,
                                       DATABASE=tmp.name + "/royale.db", BRIDGE_KEY="b" * 48,
                                       SESSION_COOKIE_SECURE=False))
        self.store = self.app.extensions["royale"]
        self.client = self.app.test_client()
        self.path = "/clan/" + quote(CLAN, safe="")
        self.today = datetime.now(TZ).date()
        self.now = int(datetime.now(TZ).timestamp())
        with self.store.db(write=True) as db:
            db.executemany("INSERT INTO clans(tag,name,added,updated,telegram,wa_enabled,wa_group) VALUES (?,?,?,?,?,1,?)",
                           [(CLAN, "Titanes", self.now, self.now, "-123", "1@g.us"),
                            (OTHER, "Otro", self.now, self.now, "-456", "2@g.us")])

    def form(self, client, url, fields, *, prepare=True):
        if prepare:
            client.get("/")
        with client.session_transaction() as session:
            csrf = session["csrf"]
        return client.post(url, data={**fields, "csrf": csrf})

    def profile(self, clan=CLAN):
        return {"tag": PLAYER, "clan": {"tag": clan, "name": "Equipo"}}

    def register(self):
        with self.store.db() as db:
            cards = [row[0] for row in db.execute("SELECT id FROM card_catalog ORDER BY id LIMIT 16")]
        profile = dict(self.profile(), currentDeck=[{"id": i} for i in cards[:8]], cards=[{"id": i} for i in cards])
        fields = dict(login="jugador", password=PASSWORD, password_confirmation=PASSWORD, clan=CLAN, player=PLAYER)
        with patch("royale.player_verification.player_profile", return_value=profile):
            self.assertEqual(self.form(self.client, "/registro", fields).status_code, 400)
            challenge = self.form(self.client, "/registro/mazo", dict(clan=CLAN, player=PLAYER, action="start"))
            self.assertEqual(challenge.status_code, 200)
            self.assertEqual(len(challenge.json["cards"]), 4)
            checked = self.form(self.client, "/registro/mazo", dict(clan=CLAN, player=PLAYER, action="check"))
            self.assertFalse(checked.json["verified"])
            with self.store.db() as db:
                expected = json.loads(db.execute("SELECT cards FROM deck_proofs").fetchone()[0])
            profile["currentDeck"] = [{"id": i} for i in cards[:4] + expected]
            checked = self.form(self.client, "/registro/mazo", dict(clan=CLAN, player=PLAYER, action="check"))
            self.assertTrue(checked.json["verified"])
            response = self.form(self.client, "/registro", fields)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/cuenta#recuperacion"))

    def test_idle_session_does_not_refresh_on_background_queries(self):
        self.login(self.client)
        with self.client.session_transaction() as session:
            browser = session["browser"]
        with self.store.db(write=True) as db:
            db.execute("UPDATE browser_sessions SET touched=? WHERE id=?", (self.now - 290, browser))
        self.assertEqual(self.client.get(self.path + "/datos").status_code, 200)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT touched FROM browser_sessions WHERE id=?", (browser,)).fetchone()[0],
                             self.now - 290)
        self.assertEqual(self.form(self.client, "/sesion/actividad", {}).status_code, 204)
        with self.store.db(write=True) as db:
            db.execute("UPDATE browser_sessions SET touched=? WHERE id=?", (self.now - 301, browser))
        self.assertEqual(self.client.get(self.path + "/datos").status_code, 302)

    def login(self, client, login="admin"):
        response = self.form(client, "/", dict(login=login, password=PASSWORD))
        self.assertEqual(response.status_code, 302)
        return response

    def test_whatsapp_recovery_requires_membership_and_replaces_password(self):
        self.register()
        phone = "synthetic-contact-digest"
        with self.store.db(write=True) as db:
            user = db.execute("SELECT id FROM users WHERE login='jugador'").fetchone()[0]
            db.execute("INSERT INTO recovery_phones VALUES (?,?,'0000')", (user, phone))
            db.execute("INSERT INTO wa_players(clan,player,phone) VALUES (?,?,?)", (CLAN, PLAYER, phone))
            db.execute("INSERT INTO members(clan,tag,name,present,joined,trophies,donations,received) VALUES (?,?,?,1,?,0,0,0)", (CLAN, PLAYER, "Jugador", self.now))
        browser = self.app.test_client()
        self.assertEqual(self.form(browser, "/recuperar", {"action": "start", "login": "jugador"}).status_code, 302)
        with browser.session_transaction() as session:
            code = session["wa_recovery"]
        reset = {"password": "nueva-clave-local", "confirm": "nueva-clave-local"}
        self.assertEqual(self.form(browser, "/recuperar", reset).status_code, 200)
        self.assertFalse(account_security.approve_whatsapp(self.store, CLAN, phone, code, []))
        self.assertTrue(account_security.approve_whatsapp(self.store, CLAN, phone, code, ["1@g.us"]))
        self.assertEqual(self.form(browser, "/recuperar", reset).status_code, 302)
        self.assertFalse(account_security.approve_whatsapp(self.store, CLAN, phone, code, ["1@g.us"]))

    def test_missions_page_tolerates_legacy_catalog_entries(self):
        self.login(self.client)
        with self.store.db(write=True) as db:
            db.execute("INSERT INTO mission_days(clan,day,template,goal,points) VALUES (?,?,?,1,2)",
                       (CLAN, self.today.isoformat(), "legacy-mission"))
            db.execute("INSERT INTO mission_selection VALUES (?, 'random', NULL, ?)", (CLAN, "legacy"))
        response = self.client.get(self.path + "/misiones")
        self.assertEqual(response.status_code, 200)
        self.assertIn("catálogo anterior", response.text)
        self.assertEqual(self.client.get(self.path).status_code, 200)

    def test_managed_whatsapp_group_claim_reuse_and_grace(self):
        endpoint = "/integraciones/whatsapp/gestionar-grupo"
        self.store.set_settings({"public_url": "https://clashbot.example.test"})
        number = str(10**10 + 5550100)
        group = "77@g.us"

        def bridge(action, **fields):
            return self.client.post(endpoint, headers={"Authorization": "Bearer " + "b" * 48},
                                    json=dict(clan=CLAN, generation=0, action=action, **fields))

        self.assertIsNone(bridge("prepare").json["group"])
        with self.store.db(write=True) as db:
            db.execute("UPDATE clans SET wa_group=NULL WHERE tag=?", (CLAN,))
        self.assertTrue(bridge("prepare").json["create"])
        self.assertFalse(bridge("prepare").json.get("create"))
        self.assertEqual(bridge("created", group=group).json["group"], group)
        self.assertEqual(bridge("prepare").json["group"], group)
        self.assertEqual(bridge("check", group=group, phone=number).json["action"], "warn")
        self.assertEqual(bridge("warned", group=group, phone=number).status_code, 200)
        self.assertEqual(bridge("check", group=group, phone=number).json["action"], "keep")
        with self.store.db(write=True) as db:
            db.execute("UPDATE wa_group_warnings SET warned=?", (self.now - 1801,))
        self.assertEqual(bridge("check", group=group, phone=number).json["action"], "remove")
        self.assertEqual(bridge("left", group=group, phone=number).status_code, 200)
        self.assertEqual(bridge("check", group=group, phone=number).json["action"], "warn")

    def test_tournament_schedule_shared_snapshot_and_public_revocation(self):
        self.login(self.client)
        self.store.set_settings({"public_url": "https://example.test"})
        end = datetime.now(TZ).replace(second=0, microsecond=0) + timedelta(minutes=5)
        start = end - timedelta(minutes=4)
        path = self.path + "/torneos"
        self.assertEqual(self.form(self.client, path, dict(
            action="schedule", tag="#2GP0RGGU", title="Torneo amistoso", zone="America/Montevideo",
            start=start.strftime("%Y-%m-%dT%H:%M"), end=end.strftime("%Y-%m-%dT%H:%M"))).status_code, 302)
        api = Mock()
        api.get.return_value = {"tag": "#2GP0RGGU", "name": "Torneo", "status": "inProgress",
                                "membersList": [{"rank": 1, "score": 8, "name": "<Jugador>"}]}
        tournaments.poll(self.store, api, int(start.timestamp()) - 1)
        api.get.assert_not_called()
        tournaments.poll(self.store, api, int(start.timestamp()))
        tournaments.poll(self.store, api, int(start.timestamp()) + 30)
        api.get.assert_called_once()
        self.assertEqual(api.get.call_args.args[0], "/tournaments/%232GP0RGGU")
        with self.store.db() as db:
            identity = db.execute("SELECT id FROM tournaments").fetchone()["id"]
        self.assertEqual(self.form(self.client, path, dict(action="share", id=identity)).status_code, 302)
        with self.store.db() as db:
            slug = db.execute("SELECT slug FROM tournaments").fetchone()["slug"]
        public_path = "/torneos/" + slug
        public = self.app.test_client()
        response = public.get(public_path)
        self.assertEqual(response.status_code, 200)
        self.assertIn("&lt;Jugador&gt;", response.text)
        self.assertIn(public_path, command_reply(self.store, CLAN, "!torneo", "whatsapp"))
        self.assertIn("&lt;Jugador&gt;", command_reply(self.store, CLAN, "/torneo #2GP0RGGU", "telegram"))
        self.assertNotIn(public_path, command_reply(self.store, OTHER, "/torneo", "telegram"))
        tournaments.poll(self.store, api, int(end.timestamp()))
        api.get.assert_called_once()
        self.assertIn("Última tabla registrada", public.get(public_path).text)
        self.form(self.client, path, dict(action="revoke", id=identity))
        self.assertEqual(public.get(public_path).status_code, 404)

    def test_tournament_discord_replaces_its_live_message_and_archives_once(self):
        self.store.set_settings({"discord_token": "example"})
        with self.store.db(write=True) as db:
            db.execute("UPDATE clans SET discord='guild' WHERE tag=?", (CLAN,))
            db.execute("""INSERT INTO tournaments(clan,tag,title,starts,ends,zone,guild,next_poll)
                          VALUES (?,?,?,?,?,'UTC','guild',?)""",
                       (CLAN, "#2GP0RGGU", "Copa", self.now-60, self.now+120, self.now-60))
        api = Mock()
        api.get.return_value = {"tag": "#2GP0RGGU", "status": "inProgress", "membersList": [
            {"rank": 1, "score": 8, "name": "Jugador"}]}
        tournaments.poll(self.store, api, self.now)
        posted, deleted, overwrites = [], [], []

        def discord_call(token, method, path, payload=None):
            if path == "/guilds/guild/channels":
                if method == "GET":
                    return []
                overwrites.append(payload["permission_overwrites"])
                return {"id": payload["name"]}
            if path == "/users/@me":
                return {"id": "bot"}
            if method == "DELETE":
                deleted.append(path)
                return None
            posted.append((path, payload["content"]))
            return {"id": str(len(posted))}

        with patch("royale.tournament_discord.discord", side_effect=discord_call):
            tournament_discord.deliver(self.store)
            self.assertEqual(len(overwrites), 2)
            self.assertEqual(overwrites[0], overwrites[1])
            api.get.return_value["membersList"][0]["score"] = 9
            tournaments.poll(self.store, api, self.now+60)
            tournament_discord.deliver(self.store)
            self.assertEqual(deleted, ["/channels/torneos-en-vivo/messages/1"])
            tournaments.poll(self.store, api, self.now+120)
            tournament_discord.deliver(self.store)
            tournament_discord.deliver(self.store)
        self.assertEqual(len(posted), 3)
        self.assertEqual(posted[-1][0], "/channels/historial-de-torneos/messages")
        self.assertIn("Última tabla registrada", posted[-1][1])

    def test_clan_history_renders_real_score_and_rank(self):
        self.login(self.client)
        with self.store.db(write=True) as db:
            clan_trends.observe(db, CLAN, self.today - timedelta(days=1), {"clanScore": 1234}, 15)
            clan_trends.observe(db, CLAN, self.today,
                                {"clanScore": 1456, "location": {"id": 99, "name": "Uruguay"}}, 16)
            db.execute("INSERT INTO clan_positions VALUES (?,?,?,?,?)", (CLAN, "local", "99", 42, self.now))
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        self.assertIn("1456", response.text)
        self.assertIn("Local · Uruguay", response.text)
        self.assertIn("#42", response.text)
        self.assertIn("<polyline", response.text)

    def test_departure_migration_and_identity_intervention(self):
        self.register()
        admin = self.app.test_client()
        self.login(admin)
        self.assertEqual(self.form(admin, "/configuracion",
                         dict(action="grant", login="jugador", clan=CLAN, role="lider")).status_code, 302)
        with patch("royale.player_verification.player_profile", return_value=self.profile(OTHER)):
            self.assertIn("/cuenta#migracion", self.login(self.client, "jugador").location)
            self.assertIn("Ya no pertenecés a ese clan", self.client.get("/cuenta").text)
            self.assertEqual(self.client.get(self.path + "/datos").status_code, 302)
            self.assertEqual(self.form(self.client, "/cuenta/migrar", {"clan": OTHER}).status_code, 302)
        self.assertEqual(self.client.get(self.path + "/datos").status_code, 404)
        self.assertEqual(self.client.get("/clan/" + quote(OTHER, safe="") + "/datos").status_code, 200)
        self.assertEqual(self.form(admin, "/configuracion/incidente",
                         dict(action="release", login="jugador", clan=OTHER)).status_code, 302)
        self.assertEqual(self.client.get("/cuenta").status_code, 302)
        with self.store.db() as db:
            profile = db.execute("SELECT player,blocked FROM web_profiles").fetchone()
            self.assertEqual(tuple(profile), (None, 1))
            self.assertGreaterEqual(db.execute("SELECT COUNT(*) FROM audit WHERE clan=?", (OTHER,)).fetchone()[0], 2)

    def test_rewards_preview_publish_and_deduplication(self):
        self.login(self.client)
        fields = {key: str(value) for key, value in rewards.DEFAULTS.items() if not isinstance(value, bool)}
        fields.update(title="Premio de copas", metric="copas-semanal", places="2", minimum="50", telegram="1", whatsapp="1")
        cutoff = reports.latest_close(self.today, fields["metric"])
        with self.store.db(write=True) as db:
            db.executemany("INSERT INTO battles VALUES (?,?,?,?,?,?,0)",
                           [(CLAN, PLAYER, "A", midnight(cutoff) + 100, "Campeona", 70),
                            (CLAN, "#2YLYVCQ", "B", midnight(cutoff) + 101, "Debajo del mínimo", 25)])
        url = self.path + "/premios"
        saved = self.form(self.client, url, {**fields, "action": "save"})
        self.assertEqual(saved.status_code, 302)
        with self.store.db() as db:
            rule = rewards.configurations(db, CLAN)[0]
        payload = {**fields, "id": rule["id"], "cutoff": cutoff.isoformat()}
        preview = self.form(self.client, url, {**payload, "action": "preview"})
        self.assertIn("Campeona", preview.text)
        self.assertNotIn("Debajo del mínimo", preview.text)
        for _ in range(2):
            self.assertEqual(self.form(self.client, url, {**payload, "action": "publish"}).status_code, 302)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*),MAX(winners) FROM reward_runs").fetchone()[:], (1, 1))
            jobs = db.execute("SELECT platform,body FROM report_outbox WHERE kind='reward' ORDER BY platform").fetchall()
        self.assertEqual([job["platform"] for job in jobs], ["telegram", "whatsapp"])
        self.assertTrue(all("Campeona" in job["body"] for job in jobs))
        self.client.get(self.path)
        self.assertNotIn("Campeona", self.client.get("/").text)
        with self.store.db(write=True) as db:
            db.execute("UPDATE report_outbox SET sent=1 WHERE kind='reward' AND platform='telegram'")
            changed = dict(rule, title="Título editado")
            db.execute("UPDATE reward_rules SET settings=? WHERE id=?", (json.dumps(changed), rule["id"]))
        lobby = self.client.get("/").text
        self.assertIn("Campeona", lobby)
        self.assertIn("Premio de copas", lobby)
        self.assertNotIn("Título editado", lobby)
        self.assertNotIn(PLAYER, lobby)
        self.client.get("/clan/" + quote(OTHER, safe=""))
        self.assertNotIn("Campeona", self.client.get("/").text)


    def test_delegation_and_discord_cards(self):
        self.register()
        admin = self.app.test_client()
        self.login(admin)
        self.assertEqual(self.form(admin, self.path + "/permisos",
                         dict(action="coleader", login="jugador", rankings="1", points="1")).status_code, 302)
        with patch("royale.player_verification.player_profile", return_value=self.profile()):
            self.login(self.client, "jugador")
        self.assertEqual(self.client.get(self.path + "/participacion").status_code, 200)
        self.assertEqual(self.client.get(self.path + "/actividad").status_code, 404)
        self.assertEqual(self.client.get(self.path + "/premios").status_code, 404)
        with self.store.db(write=True) as db:
            db.execute("INSERT INTO members(clan,tag,name,joined,present,trophies,donations,received) VALUES(?,?,?,?,1,0,0,0)",
                       (CLAN, PLAYER, "Campeona", self.now - 60))
            cards = [{"id": card, "name": "Carta", "image": None} for card in range(26000000, 26000008)]
            db.execute("INSERT INTO observed_battles VALUES(?,?,?,?,?,?,?)",
                       (CLAN, PLAYER, "mazo", self.now - 1, "ladder", 1, json.dumps(cards)))
        reply = deck_interaction(self.store, CLAN, {"jugador": PLAYER}, {})
        self.assertEqual(len(reply["data"]["embeds"]), 9)
        self.assertTrue(all("thumbnail" in item for item in reply["data"]["embeds"][1:]))
        other = deck_interaction(self.store, OTHER, {"jugador": PLAYER}, {})
        self.assertIn("No encontré", other["data"]["content"])

    def test_automatic_rewards_require_recorded_sync_and_run_once(self):
        today = self.today - timedelta(days=self.today.weekday())
        cutoff = reports.latest_close(today, "copas-semanal")
        scheduled = midnight(today) + 9 * 3600
        config = dict(rewards.DEFAULTS, title="Cierre del clan", metric="copas-semanal",
                      automatic=True, telegram=True, telegram_binding="-123")
        with self.store.db(write=True) as db:
            db.execute("INSERT INTO reward_rules(clan,settings) VALUES (?,?)", (CLAN, json.dumps(config)))
            db.execute("INSERT INTO battles VALUES (?,?,?,?,?,?,0)",
                       (CLAN, PLAYER, "A", midnight(cutoff) + 50, "Ganadora", 100))
            db.execute("UPDATE clans SET updated=? WHERE tag=?", (midnight(cutoff) - 60, CLAN))
        rewards.evaluate(self.store, scheduled)
        with self.store.db(write=True) as db:
            self.assertFalse(db.execute("SELECT 1 FROM reward_runs").fetchone())
            db.execute("UPDATE clans SET updated=? WHERE tag=?", (midnight(today), CLAN))
        rewards.evaluate(self.store, scheduled)
        rewards.evaluate(self.store, scheduled)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reward_runs").fetchone()[0], 1)
            message = db.execute("SELECT body FROM report_outbox WHERE kind='reward'").fetchone()[0]
            self.assertIn("Ganadora", message)

    def test_participation_changes_keep_the_previous_days(self):
        self.login(self.client)
        previous = self.today - timedelta(days=1)
        with self.store.db(write=True) as db:
            for day in (previous, self.today):
                db.execute("INSERT INTO participation_daily VALUES (?,?,?,?,?,?,1)",
                           (CLAN, day.isoformat(), PLAYER, "Probando", 7, 2))
        applied = self.form(self.client, self.path + "/participacion",
                            dict(decks_enabled="1", decks="9", cap="20"))
        self.assertEqual(applied.status_code, 302)
        from royale.rankings import participation_days
        with self.store.db() as db:
            old, new = participation_days(db, CLAN, previous, self.today)
        self.assertGreater(old["donation_points"], 0)
        self.assertEqual((new["donation_points"], new["deck_points"], new["score"]), (0, 18, 18))
        overview = self.client.get(self.path + "/resumen?metric=mazos-dia&window=14")
        self.assertEqual(len(overview.json["days"]), 14)
        self.assertEqual(overview.json["days"][-1]["score"], 2)
