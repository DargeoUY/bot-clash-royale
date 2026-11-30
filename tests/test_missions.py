import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from urllib.parse import quote

from royale import missions
from royale.rankings import PARTICIPATION, TZ, get_ranking, midnight
from royale.web import create_app

CLAN, OTHER = "#28P8RQUY", "#2GRYUPJ"
PLAYERS = ("#2VVQYPG", "#2VVQYPQ", "#2VVQYPR")
GUILD, CHANNEL = "100000000000000001", "100000000000000002"
BRIDGE = "b" * 48


class MissionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        with patch.dict(os.environ, {"BOOTSTRAP_ADMIN": "admin", "BOOTSTRAP_PASSWORD": "buen-password-123"}):
            app = create_app({"TESTING": True, "SECRET_KEY": "a" * 48, "BRIDGE_KEY": BRIDGE,
                              "SESSION_COOKIE_SECURE": False, "DATABASE": temporary.name + "/db"})
        self.client = app.test_client()
        self.store = app.extensions["royale"]
        self.now = datetime(2026, 11, 30, 8, 0, tzinfo=TZ)
        self.day = self.now.date()
        self.path = "/clan/" + quote(CLAN, safe="")
        with self.store.db(write=True) as db:
            db.execute("INSERT INTO clans(tag,name,added,discord,telegram,wa_enabled,wa_group,wa_generation) "
                       "VALUES (?,?,0,?, '-1001234', 1, '12345@g.us', 7)", (CLAN, "El Clan", GUILD))
            db.execute("INSERT INTO clans(tag,name,added) VALUES (?,?,0)", (OTHER, "Otro"))
            db.executemany("INSERT INTO users(id,login,password,super) VALUES (?,?,'unused',0)",
                           [(20, "propietario"), (21, "sublider")])
            db.execute("INSERT INTO access VALUES (20,?,'lider'),(21,?,'sublider')", (CLAN, CLAN))
            db.executemany("INSERT INTO members(clan,tag,name,joined,present,trophies,donations,received) "
                           "VALUES (?,?,?,?,1,0,0,0)",
                           [(CLAN, tag, f"Jugador {index}", midnight(self.day) - 3600)
                            for index, tag in enumerate(PLAYERS, 1)])

    def activate(self):
        with self.store.db(write=True) as db:
            db.execute("INSERT INTO mission_config VALUES (?,1,2,10,1,1,?,?)", (CLAN, GUILD, CHANNEL))
        with patch.dict(missions.TEMPLATES, {"donar-4": missions.TEMPLATES["donar-4"]}, clear=True):
            missions.evaluate(self.store, self.now)

    def donations(self, player, amount, day=None):
        with self.store.db(write=True) as db:
            name = db.execute("SELECT name FROM members WHERE clan=? AND tag=?", (CLAN, player)).fetchone()[0]
            db.execute("INSERT OR REPLACE INTO participation_daily VALUES (?,?,?,?,?,0,0)",
                       (CLAN, (day or self.day).isoformat(), player, name, amount))

    def ranking(self, day):
        with self.store.db() as db:
            return get_ranking(db, CLAN, PARTICIPATION, day, day)

    def as_user(self, user):
        browser = f"test-session-{user}"
        with self.store.db(write=True) as db:
            db.execute("INSERT OR REPLACE INTO browser_sessions VALUES (?,?,?)", (browser, user, int(time.time())))
        with self.client.session_transaction() as session:
            session.update(uid=user, version=1, csrf="token", browser=browser)

    def test_group_threshold_and_no_double_awards_across_months(self):
        self.activate()
        self.donations(PLAYERS[0], 4)
        missions.evaluate(self.store, self.now + timedelta(hours=6))
        self.assertEqual(self.ranking(self.day)[0]["score"], 14)
        self.donations(PLAYERS[1], 8)
        for hour in (12, 13, 13):
            missions.evaluate(self.store, self.now + timedelta(hours=hour))
        self.assertEqual([(p["score"], p["mission_points"]) for p in self.ranking(self.day)],
                         [(22, 14), (16, 12), (0, 0)])
        self.donations(PLAYERS[2], 4)
        missions.evaluate(self.store, self.now + timedelta(days=1))
        self.assertEqual([player["mission_points"] for player in self.ranking(self.day)], [14, 12, 12])
        self.assertTrue(all(p["mission_points"] == 0 for p in self.ranking(self.day + timedelta(days=1))))
        with self.store.db() as db:
            outbox = db.execute("SELECT slot,platform,body FROM mission_outbox WHERE day=?", (self.day.isoformat(),)).fetchall()
        self.assertEqual(len(outbox), 12)
        self.assertEqual({job["slot"] for job in outbox}, {"apertura", "tarde", "noche", "cierre"})
        self.assertTrue(all("Jugador 3" in job["body"] for job in outbox if job["slot"] == "cierre"))

    def test_destinations_and_retry_lease(self):
        self.activate()
        payload = {"clan": CLAN, "generation": 7}
        route = "/integraciones/whatsapp/misiones"
        headers = {"Authorization": "Bearer " + BRIDGE}
        with patch("royale.missions.time.time", return_value=self.now.timestamp()):
            self.assertEqual(self.client.post(route, json=payload).status_code, 401)
            self.assertEqual(self.client.post(route, json={**payload, "generation": 6}, headers=headers).status_code, 409)
            job = self.client.post(route, json=payload, headers=headers).json["job"]
            self.assertEqual(job["destination"], "12345@g.us")
            self.assertIsNone(self.client.post(route, json=payload, headers=headers).json["job"])
            self.client.post(route, json={**payload, "id": job["id"], "lease": job["lease"], "success": True}, headers=headers)
            self.store.set_settings({"discord_token": "example-discord", "telegram_token": "example-telegram"})
            with patch("royale.platforms.discord") as discord, patch("royale.platforms.telegram") as telegram:
                missions.deliver(self.store)
                missions.deliver(self.store)
                discord.assert_called_once()
                telegram.assert_called_once()
                self.assertEqual(discord.call_args.args[2], f"/channels/{CHANNEL}/messages")
                self.assertEqual(telegram.call_args.args[2]["chat_id"], "-1001234")
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM mission_outbox WHERE sent=1").fetchone()[0], 3)

    def test_mixed_mission_cards_and_announcements_explain_requirements_and_reward(self):
        self.as_user(20)
        page = self.client.get(self.path + "/misiones").text
        self.assertEqual(page.count('<article class="mission-card">'), len(missions.TEMPLATES))
        self.assertIn("Cumplí los dos objetivos el mismo día.", page)
        data = {"csrf": "token", "enabled": "1", "goal": "2", "points": "15",
                "mission_mode": "fixed", "mission_fixed": "mixta-1",
                "discord_channel": CHANNEL, "telegram": "1", "whatsapp": "1"}
        self.store.set_settings({"discord_token": "example"})
        with patch("royale.web.discord", return_value={"guild_id": GUILD, "type": 0}):
            self.assertEqual(self.client.post(self.path + "/misiones", data=data).status_code, 302)
        for _ in range(2):
            missions.evaluate(self.store, self.now)
        with self.store.db() as db:
            messages = db.execute("SELECT platform,slot,body FROM mission_outbox ORDER BY platform").fetchall()
        self.assertEqual([(job["platform"], job["slot"]) for job in messages],
                         [(platform, "apertura") for platform in ("discord", "telegram", "whatsapp")])
        for job in messages:
            for text in ("Doná 4 cartas", "Ganá 20 copas", "Cumplí todos los objetivos",
                         "0/2 jugadores", "15 puntos base en Participación semanal y mensual", "20% extra"):
                self.assertIn(text, job["body"])

    def test_owner_guidance_and_channel_validation(self):
        self.as_user(21)
        self.assertNotIn("Qué podés hacer como propietario", self.client.get("/").get_data(as_text=True))
        restricted = self.client.get(self.path + "/misiones")
        self.assertEqual(restricted.status_code, 200)
        self.assertNotIn("Guardar configuración", restricted.text)
        self.as_user(20)
        lobby = self.client.get("/").get_data(as_text=True)
        self.assertIn("Qué podés hacer", lobby)
        self.assertIn("Historial de actualizaciones", lobby)
        self.assertIn("Misiones diarias", lobby)
        self.assertIn("/canales", lobby)
        self.store.set_settings({"discord_token": "example"})
        data = {"csrf": "token", "goal": "3", "points": "10", "enabled": "1",
                "discord_channel": CHANNEL, "telegram": "1", "whatsapp": "1"}
        with patch("royale.web.discord", return_value={"guild_id": "3333", "type": 0}):
            self.assertEqual(self.client.post(self.path + "/misiones", data=data).status_code, 400)
        with patch("royale.web.discord", return_value={"guild_id": GUILD, "type": 0}):
            response = self.client.post(self.path + "/misiones", data=data, follow_redirects=True)
            self.assertEqual(response.status_code, 200)
            self.assertIn("Configuración de misiones guardada", response.get_data(as_text=True))
        response = self.client.get(self.path, query_string={"metric": PARTICIPATION})
        self.assertIn('data-metric="participacion-mensual"', response.get_data(as_text=True))

    def test_subleader_opens_only_the_delegated_mission_and_publishes_once(self):
        path = self.path + "/misiones"
        route = path + "/delegacion"
        day = self.day.isoformat()
        data = {"csrf": "token", "action": "schedule", "day": day, "template": "donar-8"}
        with self.store.db(write=True) as db:
            db.execute("INSERT INTO mission_config VALUES (?,1,2,10,1,1,?,?)", (CLAN, GUILD, CHANNEL))
            db.execute("INSERT INTO mission_selection VALUES (?,'fixed','copas-80','[]')", (CLAN,))
            db.execute("INSERT INTO access VALUES (21,?,'sublider')", (OTHER,))
            db.execute("INSERT INTO users(id,login,password,super) VALUES (22,'seguidor','unused',0)")
            db.execute("INSERT INTO followed_clans VALUES (22,?)", (CLAN,))
        with patch("royale.web.datetime", wraps=datetime) as clock:
            clock.now.return_value = self.now
            self.as_user(20)
            self.assertEqual(self.client.post(route, data=data).status_code, 302)
            self.assertEqual(self.client.post(route, data=data).status_code, 409)
            with self.store.db() as db:
                assignment = db.execute("SELECT id FROM mission_delegations").fetchone()[0]
            self.donations(PLAYERS[0], 8)
            missions.evaluate(self.store, self.now)
            with self.store.db() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM mission_days").fetchone()[0], 0)
            launch = {"csrf": "token", "action": "launch", "assignment": assignment}
            self.as_user(22)
            self.assertEqual(self.client.post(route, data=launch).status_code, 404)
            self.as_user(21)
            self.assertIn("Misiones diarias", self.client.get("/").text)
            page = self.client.get(path).text
            self.assertIn("Mano amiga", page)
            self.assertIn("Ejecutar misión", page)
            self.assertNotIn("Cancelar indicación", page)
            self.assertEqual(self.client.post(path, data=data).status_code, 404)
            self.assertEqual(self.client.post(route, data=data).status_code, 404)
            self.assertEqual(self.client.post(route, data={**launch, "action": "cancel"}).status_code, 404)
            self.assertEqual(self.client.post(route, data={**launch, "assignment": assignment + 1}).status_code, 404)
            other = "/clan/" + quote(OTHER, safe="") + "/misiones/delegacion"
            self.assertEqual(self.client.post(other, data=launch).status_code, 404)
            self.assertEqual(self.client.post(route, data={**launch, "template": "copas-80", "points": "50"}).status_code, 302)
            self.assertEqual(self.client.post(route, data=launch).status_code, 409)
            self.assertNotIn("Ejecutar misión", self.client.get(path).text)

        missions.evaluate(self.store, self.now)
        missions.evaluate(self.store, self.now + timedelta(days=1))
        with self.store.db() as db:
            self.assertEqual([tuple(row) for row in db.execute(
                "SELECT template,goal,points FROM mission_days ORDER BY day"
            )], [("donar-8", 2, 10), ("copas-80", 2, 10)])
            self.assertEqual(db.execute("SELECT points FROM mission_completions WHERE day=?", (day,)).fetchone()[0], 10)
            self.assertEqual(db.execute("SELECT count(*) FROM mission_outbox WHERE day=? AND slot='apertura'", (day,)).fetchone()[0], 3)
            self.assertEqual([tuple(row) for row in db.execute("SELECT actor,clan,action FROM audit ORDER BY id")],
                             [("propietario", CLAN, f"indicar misión diaria donar-8 para {day}"),
                              ("sublider", CLAN, f"ejecutar misión indicada donar-8 del {day}")])

    def test_delegation_waits_for_its_day_and_war_and_can_be_cancelled(self):
        path = self.path + "/misiones"
        route, tomorrow = path + "/delegacion", self.now + timedelta(days=1)
        day = tomorrow.date().isoformat()
        data = {"csrf": "token", "action": "schedule", "day": day, "template": "rio-1"}
        with self.store.db(write=True) as db:
            db.execute("INSERT INTO mission_config VALUES (?,1,2,10,1,1,?,?)", (CLAN, GUILD, CHANNEL))
        with patch("royale.web.datetime", wraps=datetime) as clock:
            clock.now.return_value = self.now
            self.as_user(20)
            self.assertEqual(self.client.post(route, data=data).status_code, 302)
            with self.store.db() as db:
                first = db.execute("SELECT id FROM mission_delegations").fetchone()[0]
            launch = {"csrf": "token", "action": "launch", "assignment": first}
            self.as_user(21)
            self.assertEqual(self.client.post(route, data=launch).status_code, 409)
            self.as_user(20)
            self.assertEqual(self.client.post(route, data={**launch, "action": "cancel"}).status_code, 302)
            self.assertEqual(self.client.post(route, data=data).status_code, 302)
            with self.store.db() as db:
                second = db.execute("SELECT id FROM mission_delegations").fetchone()[0]
                self.assertIn("cancelar misión indicada", db.execute("SELECT action FROM audit WHERE id=2").fetchone()[0])
            self.as_user(21)
            self.assertEqual(self.client.post(route, data=launch).status_code, 404)
            launch["assignment"] = second
            clock.now.return_value = tomorrow - timedelta(minutes=1)
            self.assertEqual(self.client.post(route, data=launch).status_code, 409)
            clock.now.return_value = tomorrow
            self.assertIn("Disponible cuando el bot registre actividad de guerra", self.client.get(path).text)
            self.assertEqual(self.client.post(route, data=launch).status_code, 409)
            with self.store.db(write=True) as db:
                db.execute("INSERT INTO participation_daily VALUES (?,?,?,'Jugador',0,0,1)", (CLAN, day, PLAYERS[0]))
                db.execute("UPDATE mission_config SET enabled=0 WHERE clan=?", (CLAN,))
            self.assertEqual(self.client.post(route, data=launch).status_code, 409)
            with self.store.db(write=True) as db:
                db.execute("UPDATE mission_config SET enabled=1 WHERE clan=?", (CLAN,))
            self.assertIn("Ejecutar misión", self.client.get(path).text)
            self.assertEqual(self.client.post(route, data=launch).status_code, 302)

    def test_owner_selects_fixed_mission_and_limits_random_pool(self):
        self.activate()
        self.as_user(20)
        path = self.path + "/misiones"
        data = {"csrf": "token", "enabled": "1", "goal": "2", "points": "10"}
        self.assertEqual(self.client.post(path, data={**data, "mission_mode": "random"}).status_code, 400)
        self.assertEqual(self.client.post(path, data={
            **data, "mission_mode": "fixed", "mission_fixed": "desconocida",
        }).status_code, 400)
        self.assertEqual(self.client.post(path, data={
            **data, "mission_mode": "fixed", "mission_fixed": "copas-80",
            "mission_pool": ["donar-8", "rio-1"],
        }).status_code, 302)
        missions.evaluate(self.store, self.now)
        tomorrow = self.now + timedelta(days=1)
        missions.evaluate(self.store, tomorrow)
        with self.store.db() as db:
            self.assertEqual([row[0] for row in db.execute(
                "SELECT template FROM mission_days ORDER BY day")], ["donar-4", "copas-80"])
            self.assertEqual(missions.selection(db, CLAN)["pool"], ["donar-8", "rio-1"])
        self.assertEqual(self.client.post(path, data={
            **data, "mission_mode": "random", "mission_pool": ["donar-8", "rio-1"],
        }).status_code, 302)
        for delta in (2, 3):
            missions.evaluate(self.store, self.now + timedelta(days=delta))
        with self.store.db() as db:
            self.assertEqual([row[0] for row in db.execute(
                "SELECT template FROM mission_days ORDER BY day")], ["donar-4", "copas-80", "donar-8", "donar-8"])

    def test_fixed_war_mission_waits_for_war_data(self):
        self.as_user(20)
        response = self.client.post(self.path + "/misiones", data={
            "csrf": "token", "enabled": "1", "goal": "2", "points": "10",
            "mission_mode": "fixed", "mission_fixed": "rio-1",
        })
        self.assertEqual(response.status_code, 302)
        missions.evaluate(self.store, self.now)
        with self.store.db(write=True) as db:
            self.assertIsNone(db.execute("SELECT template FROM mission_days").fetchone())
            db.execute("INSERT INTO participation_daily VALUES (?,?,?,'Jugador',0,0,1)",
                       (CLAN, self.day.isoformat(), PLAYERS[0]))
        missions.evaluate(self.store, self.now + timedelta(hours=1))
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT template FROM mission_days").fetchone()[0], "rio-1")

    def test_war_rotation_requires_activity(self):
        self.activate()
        with self.store.db(write=True) as db:
            db.execute("DELETE FROM mission_days")
        with patch.dict(missions.TEMPLATES,
                        {key: missions.TEMPLATES[key] for key in ("donar-4", "rio-1")}, clear=True):
            missions.evaluate(self.store, self.now)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT template FROM mission_days").fetchone()[0], "donar-4")
