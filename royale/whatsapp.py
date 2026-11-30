import hashlib
import hmac
import re
import time

from . import player_verification, suggestions
from .backups import safe_name
from .clan_ai import enabled as ai_enabled, normalized_words, onboarding_intent, registration_question
from .rankings import command_reply, tag
from .store import unlink_departed_whatsapp
from .whatsapp_context import clean

TAG_PATTERN = re.compile(r"(?<!\w)#[0289PYLQGRJCUVO]{3,15}\b", re.I)
HELLOS = {"hola", "buenas", "buen dia", "buenas tardes", "buenas noches", "que tal", "como estas", "buenas bot"}
SIGNUP = re.compile(r"\b(?:darme de alta|anotarme|empezar|arrancar)\b")
JOIN = re.compile(r"\b(?:entrar|ingresar|unirme|sumarme|unir|entro|ingreso|me sumo|me uno|formar parte|"
                  r"invitacion|(?:enlace|link) (?:al|del) grupo|acceso al grupo)\b")
LEAVE = re.compile(r"\b(?:dar(?:me)? de baja|doy de baja|dar de baja(?:me)?|baja(?:me)? (?:del|de mi) clan|"
                   r"salir(?:me)? (?:del|de mi) (?:clan|grupo|registro)|"
                   r"(?:quitar|borrar|cancelar|eliminar) mi (?:registro|vinculo)|(?:quiero|solicito) la baja)\b")
MIGRATE = re.compile(r"\b(?:migrar|mudarme de clan|cambiar(?:me)? (?:de|a otro) clan|pasarme a otro clan)\b")
DISCOVER = re.compile(r"\b(?:(?:recomenda(?:me|s|r|rias)?|recomiendame) (?:\w+ ){0,4}clan(?:es)?|clan(?:es)? (?:al|de) azar|"
                      r"(?:que|cuales) clanes|lista de clanes|buscar (?:un )?clan|sugerime (?:un )?clan|"
                      r"clanes (?:registrados|disponibles))\b")
OTHER_CLAN = re.compile(r"\b(?:otr[oa]s? (?:clanes?|opciones?)|clan(?:es)? (?:distint[oa]s?|diferentes?))\b")
WHY_CLAN = re.compile(r"\b(?:por ?que|por cual motivo) (?:\w+ ){0,4}(?:ese|este|dicho) clan\b")
WHY_ONLY_CLAN = re.compile(r"\b(?:por ?que|por cual motivo) (?:\w+ ){0,3}(?:solo|solamente|unicamente)\b")
CLAN_SCOPE = re.compile(r"\b(?:bot|sistema) (?:\w+ ){0,5}(?:funciona|trabaja|trabajar|admite|acepta|sirve|atiende) "
                        r"(?:\w+ ){0,5}clanes?\b")
REGISTRATION_STATUS = re.compile(r"\b(?:estado de mi (?:registro|inscripcion)|(?:ya )?(?:estoy|quede|figure|figuro) "
                                 r"(?:inscrit[oa]|registrad[oa]|vinculad[oa]|anotad[oa]))\b")
CANCEL_ENROLLMENT = re.compile(r"\b(?:cancelar|anular) (?:mi |la )?(?:inscripcion|solicitud|tramite)\b")
FIND_TAG = re.compile(r"\b(?:donde|como) (?:\w+ ){0,5}(?:tag|codigo)\b")
CLAN_COMPARISON = re.compile(r"\b(?:cual|que) (?:de (?:estos|esos) )?(?:clan )?(?:es (?:el )?)?mejor\b")
CLAN_RECOMMENDATION = re.compile(r"\b(?:cual|que clan)(?: de (?:estos|esos))? (?:me )?recom(?:endas|iendas)\b")
INSCRIPTION_QUESTION = re.compile(
    r"\b(?:nombre o (?:el )?(?:tag|codigo)|(?:tag|codigo) o (?:el )?nombre|"
    r"(?:alcanza|sirve|basta) (?:con )?(?:(?:el|mi) )?(?:nombre|tag|codigo)|"
    r"(?:que|cual) (?:tag|codigo|nombre) (?:te )?(?:mando|paso|necesitas|va))\b"
)
CLAN_DEFINITION = re.compile(r"\b(?:que es(?: eso| ese clan)?|que significa(?: eso)?|"
                             r"eso (?:es|seria) (?:el )?(?:nombre|tag|codigo))\b")
RULES = re.compile(r"\b(?:reglas|normas|normativas|reglamento)\b")
HELP = re.compile(r"\b(?:ayuda(?:me)?|comandos?|que (?:haces|podes hacer)|como (?:funciona|te uso))\b")
RANKING_QUESTION = re.compile(r"\b(?:rankings?|copas|trofeos|donaciones|participacion|mazos|"
                               r"guerra|miembros|jugadores (?:hay|tiene))\b")
NEXT_STEP = {"y ahora", "como sigo", "que sigue", "que hago ahora", "donde lo encuentro", "donde esta el codigo",
             "donde veo mi tag", "cual es el codigo", "cual es mi tag", "ya lo encontre", "listo"}
GROUP_COMMANDS = {"clan", "ranking", "guerra", "participacion", "participación", "donaciones"}
GROUP_ONLY = "Los rankings y la actividad se consultan en el grupo de WhatsApp de tu clan."
THANKS = {"gracias", "muchas gracias", "genial gracias"}
SIMPLE_SIGNUPS = {"quiero inscribirme", "hola quiero inscribirme", "me quiero registrar"}
CLAN_ACTIONS = {"ayuda", "baja", "ingresar", "migrar", "normas", "registrar", "seguir"}
SPECIFIC_QUESTIONS = {"aclarar-inscripcion", "comparar-clanes", "recomendar-clan", "estado", "ubicar-clan", "ubicar-jugador"}
PROFILE_GUIDE = ("Abrí tu perfil en Clash Royale, tocá el código que aparece debajo de tu nombre y elegí "
                 "«Copiar tag». Mandámelo acá, incluido el #.")
REPLY_HINTS = {
    "ayuda": "Mostré las opciones de ingreso, registro y baja.",
    "baja": "Expliqué que la baja requiere confirmar con el comando correspondiente.",
    "clanes": "Sugerí clanes para que el usuario pueda elegir en Clash Royale.",
    "ingresar": "Orienté sobre el acceso al grupo y los requisitos del registro.",
    "migrar": "Expliqué cómo elegir otro clan y vincular allí el mismo perfil.",
    "normas": "Expliqué cómo consultar las normativas del clan.",
    "recuperar": "Indiqué que el líder debe liberar el vínculo del número anterior.",
    "registrar": "Orienté sobre el registro del jugador.",
    "saludo": "Saludé y ofrecí ayuda con el trámite.",
    "seguir": "Orienté sobre el siguiente paso del trámite.",
}


def conversation(message, guide=None, followup=None, **options):
    result = {"reply": message, **options}
    if guide:
        result["guide"] = guide
    if followup:
        result.update(followup=followup, delay_ms=1600)
    return result


def normalized(value):
    return " ".join(normalized_words(value))


def natural_intent(text):
    if REGISTRATION_STATUS.search(text):
        return "estado"
    if CANCEL_ENROLLMENT.search(text):
        return "cancelar"
    if FIND_TAG.search(text):
        if "jugador" in text or "perfil" in text or "mi tag" in text:
            return "ubicar-jugador"
        if "clan" in text:
            return "ubicar-clan"
    if MIGRATE.search(text):
        return "migrar"
    if LEAVE.search(text) or text in {"baja", "darme de baja", "quiero salir"}:
        return "baja"
    if WHY_CLAN.search(text) or CLAN_SCOPE.search(text):
        return "explicar-clan"
    if INSCRIPTION_QUESTION.search(text):
        return "aclarar-inscripcion"
    if CLAN_COMPARISON.search(text):
        return "comparar-clanes"
    if CLAN_RECOMMENDATION.search(text):
        return "recomendar-clan"
    if ((OTHER_CLAN.search(text) or text in {"otro", "quiero otro", "mostrame otro", "dame otro", "prefiero otro"})
            and not re.search(r"\bno (?:quiero|necesito|busco|prefiero)\b", text)):
        return "otro-clan"
    if DISCOVER.search(text) or text == "clanes":
        return "clanes"
    if RULES.search(text):
        return "normas"
    if registration_question(text) or SIGNUP.search(text):
        return "registrar"
    if JOIN.search(text):
        return "ingresar"
    if RANKING_QUESTION.search(text):
        return "consultar-grupo"
    if HELP.search(text):
        return "ayuda"
    if text in HELLOS:
        return "saludo"
    return None


def clan_rules(db, clan, name):
    row = db.execute("SELECT rules FROM clan_rules WHERE clan=?", (clan,)).fetchone()
    if not row or not row["rules"].strip():
        return f"El líder de {name} todavía no publicó las normativas."
    return f"📜 *Normativas de {name}*\n\n{row['rules']}"


def reply(store, info, data, secret, chats):
    direct = data.get("group") is None
    media = data.get("media")
    text = data.get("text")
    if not isinstance(text, str):
        return None
    text = text.strip()[:950]
    if not text:
        if not direct or media not in ("audio", "archivo"):
            return None
        text = "!contenido"
    suggestion_command, *suggestion_parts = text.split(maxsplit=1)
    suggestion_payload = suggestion_parts[0] if suggestion_parts else ""
    if suggestion_command.startswith(("!", "/")):
        feedback = suggestions.parse(suggestion_payload, suggestion_command[1:].casefold())
    else:
        feedback = suggestions.parse(text) if direct else None
    addressed = re.match(r"^(?:hola[ ,!.]+)?bot\s*[:,]\s*(.+)$", text, re.I)
    if addressed and direct:
        text = addressed[1]
    verb, _, payload = re.sub(r"\s+", " ", text).partition(" ")
    command = verb[1:].casefold() if verb.startswith(("!", "/")) else ""
    command = {"ingrensar": "ingresar", "entrar": "ingresar", "reglas": "normas", "normativas": "normas"}.get(command, command)
    payload = payload.strip()
    if not direct and not command:
        return None

    def identity(field, pattern):
        value = data.get(field, "")
        if isinstance(value, str) and re.fullmatch(pattern, value):
            return hmac.new(secret.encode(), f"wa:{field}:{value}".encode(), hashlib.sha256).hexdigest()
        return None

    phone = identity("phone", r"[1-9][0-9]{5,14}")
    lid = identity("lid", r"[0-9]{5,22}")
    if not (phone or lid):
        return None
    clan = info["tag"]
    peer_clans = data.get("peer_clans")
    candidates = sorted({clan} | {item for item in (peer_clans if direct and isinstance(peer_clans, list) else [])
                                 if isinstance(item, str) and re.fullmatch(r"#[0289PYLQGRJCUV]{3,15}", item)})
    now = int(time.time())
    with store.db() as db:
        choices = db.execute(f"""
            SELECT tag,name FROM clans WHERE wa_enabled=1 AND tag IN ({','.join('?' for _ in candidates)})
            ORDER BY name,tag
        """, candidates).fetchall()
        peers = sorted({clan} | {row["tag"] for row in choices})
        slots = ",".join("?" for _ in peers)
        linked = {row["clan"]: row for row in db.execute(f"""
            SELECT p.clan,p.player,p.phone,p.lid,m.present,m.name,v.verified,c.updated FROM wa_players p
            JOIN clans c ON c.tag=p.clan
            LEFT JOIN members m ON m.clan=p.clan AND m.tag=p.player
            LEFT JOIN player_verified v ON v.clan=p.clan AND v.player=p.player AND v.platform='whatsapp'
            WHERE p.clan IN ({slots}) AND (p.phone=? OR (p.lid=? AND (p.phone IS NULL OR ? IS NULL)))
            ORDER BY p.clan
        """, (*peers, phone, lid, phone))}
        intent = db.execute(f"""
            SELECT clan FROM wa_join WHERE clan IN ({slots}) AND chosen=1
              AND (phone=? OR (lid=? AND (phone IS NULL OR ? IS NULL))) AND expires>?
            ORDER BY expires DESC,clan LIMIT 1
        """, (*peers, phone, lid, phone, now)).fetchone()
        registered_count = db.execute("SELECT count(*) FROM clans").fetchone()[0] if direct else 0
    if direct and command == "recuperar" and re.fullmatch(r"[A-Za-z0-9_-]{24}", payload):
        from .account_security import approve_whatsapp
        verified_groups = data.get("recovery_groups")
        groups = verified_groups if isinstance(verified_groups, list) else []
        for peer in peers:
            if approve_whatsapp(store, peer, phone, payload, groups):
                return "Confirmación recibida. Volvé al navegador para elegir tu contraseña."
        return "No pude confirmar la recuperación. Revisá el código y el número registrado en tu clan."
    member = linked.get(clan)
    active = sorted(key for key, row in linked.items() if row["present"] == 1 or (
        row["verified"] and row["verified"] >= now - 600
        and (row["verified"] > (row["updated"] or 0)
             or row["present"] is None and row["verified"] == row["updated"])))
    active_clan = active[0] if len(active) == 1 else None
    selected = intent["clan"] if intent else None

    def forward(target):
        if direct and data.get("route_shared") is True:
            return {"route": target}

    def display_name(clan_tag):
        return next(safe_name(row["name"]) for row in choices if row["tag"] == clan_tag)

    if feedback is not None:
        if not direct:
            return "Mandame la sugerencia en el chat con el bot. Ahí podés elegir si va para el clan o para ClashBot."
        target, message = feedback
        linked_clan = active_clan
        routed = linked_clan if target == "clan" and linked_clan else peers[0]
        if clan != routed:
            return forward(routed)
        if not target or not message:
            return conversation(suggestions.help_text("!"))
        event = data.get("message_id")
        event = event if isinstance(event, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,160}", event) else None
        contact = linked.get(linked_clan)
        return conversation(suggestions.submit(store, "whatsapp", phone or lid, event, target, message,
                                               clan=linked_clan, player=contact["player"] if contact else None))
    if not direct:
        if command in {"ingresar", "registrar", "migrar", "baja", "recuperar", "verificar"}:
            return "Gestioná el ingreso, el registro o la baja en el chat con el bot."
        if clan not in active:
            target = data.get("bot_phone")
            link = (f"\nhttps://wa.me/{target}?text=%21ingresar%20%23{clan[1:]}"
                    if isinstance(target, str) and re.fullmatch(r"[1-9][0-9]{5,14}", target) else "")
            return f"Para usar los comandos del grupo, completá tu registro en el chat con el bot.{link}"
        if command == "normas":
            with store.db() as db:
                return clan_rules(db, clan, safe_name(info["name"]))
        if command == "preguntar":
            return "Usá !ayuda para ver todos los comandos del grupo."
        return command_reply(store, clan, text, platform="whatsapp")

    name = safe_name(info["name"])
    if "confirmed_group" in data:
        if (clan in active and command == "normas" and payload == clan
                and info["wa_group"] and data["confirmed_group"] == info["wa_group"]):
            with store.db() as db:
                return clan_rules(db, clan, name)
        return None

    receiver = identity("bot_phone", r"[1-9][0-9]{5,14}") or identity("bot_lid", r"[0-9]{5,22}") or peers[0]
    chat = (receiver, phone or lid)
    event_id = data.get("message_id")
    if not isinstance(event_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", event_id):
        event_id = None
    question = payload if command == "preguntar" else text
    natural = normalized(question)
    conversational = command in {"", "preguntar"}
    action = natural_intent(natural) if conversational else command
    local_action = action
    requested = TAG_PATTERN.search(payload if command else text)
    playing_tag = tag(requested.group()) if requested else None
    explicit_player = command == "registrar" and payload.casefold().startswith("jugador ")
    tag_only = not command and bool(TAG_PATTERN.fullmatch(text))
    name_matches = {}
    for row in choices:
        key = normalized(row["name"])
        name_matches.setdefault(key, []).append(row["tag"])
    names = {key: tags[0] for key, tags in name_matches.items() if key and len(tags) == 1}

    is_question = "?" in question or "¿" in question
    named = names.get(natural) if conversational and not is_question else None
    mentioned = set()
    if conversational:
        mentioned = {clan_tag for key, clan_tag in names.items() if f" {key} " in f" {natural} "}
        mentioned.update(clan_tag for value in TAG_PATTERN.findall(question) if (clan_tag := tag(value)) in peers)
    referred = next(iter(mentioned)) if len(mentioned) == 1 else None
    offered_clans = chats.offered_clans(chat)
    if conversational and WHY_ONLY_CLAN.search(natural) and (referred or re.search(r"\bclanes?\b", natural)):
        action = "explicar-clan"
    if conversational and (
        (is_question and natural in names)
        or ((referred or len(offered_clans) == 1) and CLAN_DEFINITION.search(natural))
    ):
        action = "aclarar-inscripcion"
    if action == "otro-clan" and referred and (
        playing_tag == referred or any(row["tag"] == referred and row["name"] == question for row in choices)
    ):
        action = "ingresar"
    context_clan = referred or selected or active_clan or peers[0]
    if (conversational and question and not (tag_only or named or natural in THANKS or natural in SIMPLE_SIGNUPS)
            and action not in {"saludo", "consultar-grupo", "normas", "otro-clan", "explicar-clan"} and event_id):
        if clan != context_clan:
            return forward(context_clan)
        stage = ("registrado en el clan de la consulta" if clan in active else "clan elegido, esperando el tag del jugador"
                 if selected == clan else "sin registro vigente para este clan")
        event = f"{receiver}:{phone or lid}:{event_id}"
        situation = {
            "paso": "registrar_perfil" if selected else "perfil_vinculado" if linked else "elegir_clan",
            "cantidad_clanes_registrados": registered_count,
            "cantidad_clanes_habilitados_en_este_whatsapp": len(choices),
            "opciones_de_inscripcion": [clean(safe_name(row["name"])[:80]) for row in choices[:6]],
            "ya_se_mostraron_opciones": bool(offered_clans),
        }
        if selected:
            situation["clan_pendiente"] = clean(display_name(selected)[:80])
        if referred:
            situation["clan_mencionado"] = clean(display_name(referred)[:80])
        interpreted = onboarding_intent(store, secret, clan, lid or phone, event, question, stage=stage,
                                        history=chats.history(chat, event_id), situation=situation)
        if action not in SPECIFIC_QUESTIONS or interpreted == "fuera":
            action = interpreted or action

    def respond(message, guide=None, followup=None, *, hint=None, offered=(), **options):
        if event_id and action not in GROUP_COMMANDS | {"consultar-grupo"} and (offered or ai_enabled(store, clan)):
            chats.remember(chat, event_id, question, hint or REPLY_HINTS.get(action, "Pedí que aclare qué necesita."),
                           offered=offered)
        return conversation(message, guide, followup, **options)

    chosen = None
    lookup_clan = action in CLAN_ACTIONS or tag_only
    if lookup_clan and not explicit_player:
        if conversational:
            chosen = referred
        elif playing_tag in peers:
            chosen = playing_tag
        else:
            chosen = names.get(normalized(payload))
    if named and action != "otro-clan":
        chosen = named
    if len(mentioned) > 1 and action in CLAN_ACTIONS:
        if clan != context_clan:
            return forward(context_clan)
        return respond("Nombraste más de un clan. ¿Con cuál querés seguir? Mandame su nombre o su tag.",
                       hint="Pedí que elija un solo clan para continuar.")

    unknown_clan = action in {"ingresar", "normas", "migrar"} and playing_tag and not chosen
    unknown_target = command in {"ingresar", "normas", "migrar"} and payload and not chosen and normalized(payload) != "actual"
    named_elsewhere = conversational and action in (None, "fuera", "otro-clan") and not (is_question or chosen or tag_only)
    unlinked_tag = tag_only and not (selected or chosen)
    if unknown_clan or unknown_target or named_elsewhere or unlinked_tag:
        requested_name = payload if command else question
        with store.db() as db:
            matches = db.execute("SELECT tag,name FROM clans WHERE tag=? OR name=? COLLATE NOCASE ORDER BY tag LIMIT 2",
                                 (playing_tag, requested_name)).fetchall()
        match = matches[0] if len(matches) == 1 else None
        if match and match["tag"] not in peers and (not named_elsewhere or local_action != "otro-clan" or match["tag"] in offered_clans):
            if clan != context_clan:
                return forward(context_clan)
            return respond(f"{safe_name(match['name'])} está registrado en ClashBot. "
                           "El ingreso por este número está sin habilitar para ese clan. Consultá con su líder cómo seguir.")
    if unknown_clan or unknown_target:
        if clan != peers[0]:
            return forward(peers[0])
        return respond("No encontré ese clan registrado en ClashBot con ese dato. Revisá el nombre o el tag. "
                       "Si todavía no está en el sistema, quien lo administra puede agregarlo desde el panel.")

    if action == "baja":
        if command == "baja":
            target = chosen if payload else next(iter(linked)) if len(linked) == 1 else None
        else:
            target = chosen or (next(iter(linked)) if len(linked) == 1 else None)
        routed = target if target in linked else peers[0]
        if command == "baja" and clan != routed:
            return forward(routed)
        if not linked:
            return respond("Este número no tiene ningún registro de WhatsApp en el bot. Si querés anotarte, escribime !registrar.")
        if target not in linked:
            options = "\n".join(f"• {display_name(key)} · !baja {key}" for key in linked)
            return respond("Elegí el registro que querés quitar y mandame el comando de ese clan.\n\n" + options)
        if command != "baja":
            return respond(f"¿Querés quitar tu registro de WhatsApp de {display_name(target)}? "
                           f"Para confirmarlo, mandame !baja {target}. Tus estadísticas de juego se conservan.")
        player = linked[clan]["player"]
        with store.db(write=True) as db:
            removed = db.execute("""
                DELETE FROM wa_players WHERE clan=? AND player=?
                  AND (phone=? OR (lid=? AND (phone IS NULL OR ? IS NULL)))
            """, (clan, player, phone, lid, phone)).rowcount
            if removed:
                db.execute("DELETE FROM player_verified WHERE clan=? AND platform='whatsapp' AND player=?", (clan, player))
                db.execute("DELETE FROM wa_join WHERE clan=? AND (phone=? OR (lid=? AND (phone IS NULL OR ? IS NULL)))",
                           (clan, phone, lid, phone))
        if not removed:
            return respond("El registro ya no está activo. Podés escribir !registrar para anotarte de nuevo.")
        return respond(f"Listo, te di de baja del registro de {name}. Si querés anotarte en un clan, escribime !registrar.",
                       hint="Confirmé que se quitó el registro de WhatsApp.")

    routed = chosen or (context_clan if conversational else selected or active_clan or peers[0])
    if clan != routed:
        return forward(routed)

    def clear_pending_clan(db):
        db.execute(f"""
            DELETE FROM wa_join WHERE clan IN ({slots})
              AND (phone=? OR (lid=? AND (phone IS NULL OR ? IS NULL)))
        """, (*peers, phone, lid, phone))

    def help_text():
        if selected:
            status = f"Elegiste {display_name(selected)}. Ahora mandame el tag de tu perfil."
        elif active_clan:
            status = f"Estás registrado en {display_name(active_clan)}."
        else:
            status = "Primero elegí un clan. Después te pido el tag de tu perfil de Clash Royale."
        return status + ("\n\n📱 *Ingreso y registro*\n\n"
                         "1. *!ingresar* — Elegir clan o gestionar el acceso si ya registraste tu perfil.\n"
                         "2. *!registrar #TUTAG* — Vincular tu perfil al clan que elegiste.\n"
                         "🔄 *!migrar* — Cambiar tu registro a otro clan.\n"
                         "👋 *!baja* — Quitar tu registro de WhatsApp.\n\n"
                         "Si estás buscando clan, escribime «recomendame un clan».")

    def clans_guide(migration=False):
        prompt = "¿A qué clan querés migrar?" if migration else "¿A qué clan querés unirte?"
        if natural == "hola" or natural.startswith("hola "):
            prompt = "¡Hola! " + prompt
        instructions = ("Mandame el nombre o el tag del clan que elegiste. "
                        "El tag aparece junto a «Clan tag» en la ficha del clan en Clash Royale.")
        if migration:
            destinations = [row for row in choices if row["tag"] not in linked][:12]
            if destinations:
                options = "\n".join(f"• {safe_name(row['name'])} · {row['tag']}" for row in destinations)
                instructions += f"\n\nOpciones con ingreso habilitado por este número\n{options}"
        return respond(prompt, guide="tag-clan", followup=instructions,
                       hint="Pedí el nombre o tag del clan. El tag del perfil se pide recién después.")

    def registered_scope():
        status = ("Por ahora hay un solo clan registrado en el sistema." if registered_count == 1
                  else f"Actualmente hay {registered_count} clanes registrados en el sistema.")
        return f"ClashBot puede trabajar con cualquier clan de Clash Royale. {status}"

    def player_guide():
        with store.db(write=True) as db:
            clear_pending_clan(db)
            db.execute("INSERT INTO wa_join(clan,phone,lid,expires,chosen) VALUES (?,?,?,?,1)", (clan, phone, lid, now + 3600))
        instructions = PROFILE_GUIDE
        if linked and clan not in linked:
            instructions = ("Cuando ya estés en el nuevo clan en Clash Royale, mandame el tag del perfil que tenías vinculado. "
                            + instructions)
        return respond(f"Guardé tu inscripción en {name}. Ahora registrá tu perfil. {instructions}", "tag-jugador",
                       hint="Expliqué dónde está el tag del perfil y pedí que me lo mande para vincularlo.", offered=(clan,))

    if action == "ayuda":
        return respond(help_text())
    if action == "contenido":
        step = ("Para seguir, mandame el tag de tu jugador." if selected
                else "Escribime si querés acceso al grupo, migrar o dar de baja tu perfil." if linked
                else "Si querés inscribirte, escribime el nombre o tag del clan.")
        return respond(f"Mandame tu consulta por escrito, así te puedo guiar. {step}",
                       hint="Pedí la consulta por escrito según el paso del trámite.")
    if action == "estado":
        if selected:
            reply_text = f"Tenés una inscripción pendiente en {display_name(selected)}. Falta el tag de tu perfil de jugador."
        elif active_clan:
            reply_text = f"Tu perfil figura vinculado a {display_name(active_clan)}. Pedime el acceso al grupo si todavía te falta entrar."
        elif linked:
            reply_text = "Hay un vínculo anterior, aunque tu perfil no figura activo en ese clan. Si cambiaste de clan, podés usar !migrar."
        else:
            reply_text = "La inscripción empieza al elegir un clan. Mandame su nombre o tag para empezar."
        return respond(reply_text, hint="Informé el estado real de la inscripción o el vínculo.")
    if action == "cancelar":
        if not selected:
            return respond("Tu perfil vinculado se conserva. Si querés quitar un vínculo, escribime !baja."
                           if linked else "No hay una inscripción pendiente. Para empezar una, usá !ingresar.")
        if command != "cancelar":
            return respond("Si querés descartar solo la inscripción pendiente, confirmá con !cancelar.")
        with store.db(write=True) as db:
            clear_pending_clan(db)
        return respond("Cancelé la inscripción pendiente. Podés empezar de nuevo con !ingresar.",
                       hint="Se canceló solo el trámite pendiente.")
    if action == "ubicar-clan":
        return respond("Buscá el clan en Clash Royale y abrí su ficha. Ahí aparecen el nombre y el tag del clan junto a «Clan tag».",
                       "tag-clan", hint="Mostré dónde encontrar el tag de un clan.")
    if action == "ubicar-jugador":
        if not selected and not linked:
            return respond("Primero elegí el clan con !ingresar. Si querés ir ubicando el tag del jugador, "
                           "abrí tu perfil y mirá debajo de tu nombre.", "tag-jugador",
                           hint="Expliqué dónde mirar el tag y que falta elegir el clan.")
        return respond(PROFILE_GUIDE, "tag-jugador", hint="Mostré dónde está el tag del jugador.")
    if action == "fuera":
        step = ("Para seguir con tu inscripción, mandame el tag del jugador." if selected
                else "Si querés cambiar de clan, escribime !migrar. Para quitar tu vínculo, usá !baja." if linked
                else "Si querés empezar, escribime «quiero entrar a un clan».")
        return respond(f"Puedo ayudarte con el ingreso a clanes, el registro del perfil, la migración y la baja. {step}",
                       hint="Guié la consulta hacia los trámites de WhatsApp.")
    if conversational and is_question and chosen and action in {"ingresar", "migrar", "registrar"} and not (selected or linked):
        return respond(f"{name} está disponible para inscribirte desde acá. Si querés elegirlo, "
                       "mandame solo el nombre o tag del clan.", hint="Confirmé que el clan es una opción sin inscribir.")
    if action == "aclarar-inscripcion":
        offered_here = offered_clans & set(peers)
        example = referred or selected or active_clan
        if not example and len(offered_here) == 1:
            example = next(iter(offered_here))
        detail = f"{display_name(example)} es el nombre del clan y {example} es su tag. " if example else ""
        if selected:
            reply_text = (f"Ya guardé tu inscripción en {display_name(selected)}. Ahora necesito el tag de tu jugador, "
                          "que aparece debajo de tu nombre en el perfil de Clash Royale.")
        else:
            reply_text = ("Para inscribirte, alcanza con mandar el nombre del clan o su tag. "
                          "Una vez que lo elijas, te pido el tag de tu jugador, que es otro código.")
        return respond(detail + reply_text, hint="Aclaré la diferencia entre nombre y tag del clan y el tag del jugador.")
    if action == "explicar-clan":
        return respond(f"{registered_scope()} Las sugerencias salen de ese registro. "
                       "Si querés inscribirte en alguno, vos elegís cuál.",
                       hint="Distinguí la capacidad del bot de los clanes registrados en el sistema.")
    if action in {"clanes", "otro-clan", "recomendar-clan", "comparar-clanes"}:
        excluded = set()
        if action == "otro-clan":
            excluded = offered_clans | set(linked)
            if selected:
                excluded.add(selected)
                if local_action == "otro-clan" and (not is_question or not conversational):
                    with store.db(write=True) as db:
                        clear_pending_clan(db)
            if registered_count == 1 and len(choices) == 1:
                excluded.add(choices[0]["tag"])
        with store.db() as db:
            skip = f"WHERE tag NOT IN ({','.join('?' for _ in excluded)})" if excluded else ""
            rows = db.execute(f"SELECT tag,name FROM clans {skip} ORDER BY random() LIMIT 3", tuple(excluded)).fetchall()
        if not rows:
            if registered_count == 1:
                return respond(f"{registered_scope()} Si querés sumar otro, quien lo administra puede agregarlo desde el panel.",
                               hint="Expliqué que falta registrar otro clan en el sistema para recomendarlo.")
            return respond("Ya te mostré las alternativas registradas que tengo para recomendarte.")
        options = "\n".join(f"• {safe_name(row['name'])} · {row['tag']}" for row in rows)
        if registered_count == 1:
            prompt = registered_scope()
            hint = "Expliqué que hay un solo clan registrado en el sistema y lo mostré a pedido."
        else:
            prompt = ("No tengo una clasificación de clanes. Podés revisar sus requisitos en Clash Royale."
                      if action == "comparar-clanes" else "Podés buscar estos clanes registrados en Clash Royale.")
            hint = REPLY_HINTS["clanes"]
        return respond(f"{prompt} Si te interesa alguno, mandame su nombre o tag y te digo cómo seguir.\n\n{options}",
                       hint=hint, offered=tuple(row["tag"] for row in rows))
    if action == "consultar-grupo" or action in GROUP_COMMANDS:
        return respond(GROUP_ONLY)
    if action == "saludo" and linked:
        if active_clan:
            return respond(f"¡Hola! ¿Cómo andás? Estás registrado en {display_name(active_clan)}. "
                                "¿En qué te doy una mano? Si buscás entrar al grupo, escribime !ingresar.")
        return respond("¡Hola! ¿En qué te doy una mano? Escribime «ayuda» para ver cómo gestionar tu registro.")
    if action == "recuperar":
        return respond("Si cambiaste de número, pedile al líder que libere el vínculo anterior y escribime de nuevo.")

    if action == "migrar":
        if not chosen:
            return clans_guide(migration=bool(linked))
        if clan in linked:
            return respond(f"Tu perfil ya está vinculado a {name}. Elegí otro clan para migrar.")
        return player_guide()

    if action in {"ingresar", "normas"}:
        if not (chosen or active_clan or selected):
            return clans_guide()
        if clan not in active:
            if clan in linked:
                return respond(f"Tu registro en {name} ya no figura activo. Si volviste al clan, esperá a la próxima "
                               "sincronización. Si cambiaste de clan, escribime !migrar.")
            return player_guide()
        group = info["wa_group"]
        if not group:
            return respond(f"El líder de {name} todavía tiene que vincular el grupo de WhatsApp.")
        if action == "normas":
            return respond(f"Vas a poder ver las normativas de {name} una vez que estés en el grupo. "
                                "Si te falta entrar, escribime !ingresar.", rules_group=group)
        with store.db() as db:
            invite = db.execute("SELECT url FROM wa_invites WHERE clan=? AND group_id=?", (clan, group)).fetchone()
            admission = db.execute("SELECT 1 FROM wa_group_admission WHERE clan=? AND group_id=?", (clan, group)).fetchone()
        if admission or member["present"] != 1:
            observed_after = int(time.time())
            try:
                profile = player_verification.player_profile(store, member["player"])
            except ValueError as error:
                return respond(str(error))
            if (profile.get("clan") or {}).get("tag") != clan:
                with store.db(write=True) as db:
                    removed = unlink_departed_whatsapp(db, clan, member["player"], observed_after)
                if removed:
                    return respond(f"Clash Royale indica que tu perfil ya salió de {name}. Di de baja ese registro. "
                                   "Si cambiaste a otro clan, escribime !migrar.")
                return respond(f"Clash Royale indica que tu perfil ya salió de {name}. Podés escribir !migrar.")
        if admission:
            return respond(f"Voy a intentar sumarte al grupo de {name}.", add_group=group,
                                rules_group=group, fallback=invite["url"] if invite else None)
        step = (f"Te paso el enlace para entrar al grupo de {name}. Cuando estés adentro, podés pedirme las normativas.\n{invite['url']}"
                if invite else f"El líder de {name} todavía tiene que cargar el enlace del grupo.")
        hint = "Ofrecí la invitación al grupo." if invite else "Dije que el líder aún tiene que cargar el enlace."
        return respond(step, rules_group=group, hint=hint)

    if chosen and (action == "registrar" or named or tag_only) and not explicit_player:
        if clan in linked:
            return respond(f"Tu perfil ya está vinculado a {name}. Escribime !ingresar para gestionar el acceso al grupo.")
        return player_guide()
    if playing_tag and (action == "registrar" or tag_only):
        if not selected:
            if active_clan:
                return respond(f"Tu perfil ya está vinculado a {display_name(active_clan)}. Para cambiar de clan, escribime !migrar.")
            return clans_guide()
        result = player_verification.handle(store, "whatsapp", phone or lid, "registrar", playing_tag,
                                            eligible={selected}, alternate=lid, whatsapp_peers=peers,
                                            whatsapp_selection=selected)
        if not result.get("registered"):
            return respond(result["reply"], hint="Avisé que el registro no se pudo completar.")
        message = f"¡Listo! Tu perfil quedó vinculado a {name}." if linked and clan not in linked else result["reply"]
        with store.db() as db:
            rules = clan_rules(db, clan, name)
            access = db.execute("""
                SELECT c.wa_group, i.url FROM clans c LEFT JOIN wa_invites i ON i.clan=c.tag AND i.group_id=c.wa_group
                WHERE c.tag=? AND c.wa_enabled=1
            """, (clan,)).fetchone()
        if access and access["url"]:
            invitation = f"Enlace al grupo de WhatsApp de {name}\n{access['url']}"
            hint = "Confirmé el registro y envié las normativas y la invitación al grupo del clan."
        else:
            invitation = (f"El líder de {name} todavía tiene que cargar el enlace del grupo."
                          if access and access["wa_group"] else f"El líder de {name} todavía tiene que vincular el grupo de WhatsApp.")
            hint = "Confirmé el registro e indiqué que falta configurar el acceso al grupo."
        return respond(f"{message}\n\n{rules}\n\n{invitation}", hint=hint)
    if action == "seguir" and active_clan and not selected:
        return respond(f"Tu perfil ya está vinculado a {display_name(active_clan)}. "
                       "Si querés el enlace del grupo, podés pedírmelo acá.")
    if action in {"registrar", "verificar", "saludo", "seguir"} or (selected and natural in NEXT_STEP and action != "fuera"):
        if linked and not selected:
            return respond("Ya hay un perfil vinculado a este número. Usá !ingresar para gestionar el acceso o !migrar si cambiaste de clan.")
        return player_guide() if selected else clans_guide()
    if action == "agradecer" or (not command and natural in THANKS):
        return respond("¡De nada!")
    if command and command != "preguntar":
        return respond("No encontré ese comando. Escribime !ayuda y te muestro las opciones.")
    if selected:
        return respond(f"Para seguir con tu registro en {display_name(selected)}, mandame el tag de tu perfil, incluido el #. "
                            "Si buscabas otra cosa, escribime «ayuda».")
    return respond("¿En qué te puedo ayudar? Podés decirme que querés ingresar a un clan, registrar tu perfil "
                        "o gestionar una baja. Si estás buscando clan, pedime una recomendación.")
