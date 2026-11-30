import path from "node:path";
import { mkdir, readdir, rm } from "node:fs/promises";
import { setTimeout as delay } from "node:timers/promises";
import makeWASocket, { Browsers, DisconnectReason, generateMessageIDV2, useMultiFileAuthState } from "@whiskeysockets/baileys";
import pino from "pino";
import QRCode from "qrcode";
import { syncManagedGroup } from "./managed_group.mjs";
import { messageInput, contactIds, groupHasContact, isSelfChat } from "./whatsapp_input.mjs";

process.umask(0o077);
const origin = (process.env.BRIDGE_URL || "http://127.0.0.1:18080").replace(/\/$/, "");
const key = process.env.BRIDGE_KEY || "";
if (key.length < 32) throw new Error("Definí BRIDGE_KEY con al menos 32 caracteres.");
const root = path.resolve(process.env.WA_DATA || "data/whatsapp");
const log = pino({ level: "silent" });
const sessions = new Map();
const directSeen = new Set();
const outboundIds = new Set();
const directIncoming = new Map();
const guidePaths = new Map([
  ["tag-clan", "/static/images/tag-clan.jpg"],
  ["tag-jugador", "/static/images/tag-jugador.jpg"]
]);
const validTag = /^#[0289PYLQGRJCUV]{3,15}$/;
const active = entry => sessions.get(entry.clan) === entry && !entry.stopped;

async function api(route, body) {
  const response = await fetch(origin + "/integraciones/whatsapp/" + route, {
    method: body ? "POST" : "GET",
    headers: { Authorization: "Bearer " + key, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(route === "comando" ? 14000 : 7000)
  });
  if (!response.ok) throw new Error("El panel devolvió " + response.status);
  return response.json();
}

async function publish(entry) {
  if (!active(entry)) return;
  await api("estado", {
    clan: entry.clan, generation: entry.generation, state: entry.state, qr: entry.qr, groups: entry.groups
  }).catch(() => {});
}

async function stop(entry) {
  entry.stopped = true;
  sessions.delete(entry.clan);
  const socket = entry.socket;
  entry.socket = null;
  if (socket) {
    await Promise.race([socket.logout().catch(() => {}), delay(3500)]);
    socket.end(undefined);
  }
  await entry.saveChain.catch(() => {});
  await rm(entry.directory, { recursive: true, force: true });
}

async function identifySender(socket, message, group) {
  const { key } = message;
  const original = key.fromMe ? contactIds(socket.user?.id, socket.user?.lid) :
    group ? contactIds(key.participant, key.participantAlt) : contactIds(key.remoteJid, key.remoteJidAlt);
  const ids = { ...original };
  const mapping = socket.signalRepository?.lidMapping;
  if (ids.phone && !ids.lid && mapping) {
    const lid = await mapping.getLIDForPN(ids.phone + "@s.whatsapp.net").catch(() => undefined);
    ids.lid = contactIds(lid).lid;
  } else if (ids.lid && !ids.phone && mapping) {
    const pn = await mapping.getPNForLID(ids.lid + "@lid").catch(() => undefined);
    ids.phone = contactIds(pn).phone;
  }
  const owner = contactIds(socket.user?.id, socket.user?.lid);
  return { ...ids, bot_phone: owner.phone, bot_lid: owner.lid };
}

function sharedClans(socket) {
  const owner = contactIds(socket.user?.id, socket.user?.lid);
  return [...sessions.values()].filter(entry => {
    if (!active(entry) || entry.state !== "conectado") return false;
    const peer = contactIds(entry.socket?.user?.id, entry.socket?.user?.lid);
    return (owner.phone && owner.phone === peer.phone) || (owner.lid && owner.lid === peer.lid);
  }).map(entry => entry.clan).sort();
}

function remember(seen, id, limit) {
  seen.add(id);
  if (seen.size > limit) seen.delete(seen.values().next().value);
}

async function sendReply(socket, chat, content, options) {
  const id = generateMessageIDV2(socket.user?.id);
  remember(outboundIds, id, 4000);
  return socket.sendMessage(chat, content, { ...options, messageId: id });
}

async function joinReply(entry, socket, chat, sender, request, result) {
  const group = result.rules_group;
  if (!group) return result.reply;
  if (entry.group !== group) return null;
  const metadata = await socket.groupMetadata(group).catch(() => undefined);
  let entered = groupHasContact(metadata?.participants, sender);
  let added = false;
  if (!active(entry) || entry.socket !== socket || entry.group !== group) return null;
  if (!entered && result.add_group === group) {
    try {
      const updates = await socket.groupParticipantsUpdate(group, [chat], "add");
      added = updates.some(update => String(update.status) === "200");
      entered = added;
    } catch {
      // The invitation is the fallback if WhatsApp declined the request.
    }
    if (!entered) {
      return result.fallback
        ? "Podés entrar con esta invitación: " + result.fallback
        : "No pude sumarte al grupo. Pedile una invitación a quien lo administra.";
    }
  }
  if (!entered) return result.reply;
  if (!active(entry) || entry.socket !== socket || entry.group !== group) return null;
  const confirmation = await api("comando", {
    ...request, clan: entry.clan, generation: entry.generation, text: "!normas " + entry.clan, confirmed_group: group
  }).catch(() => null);
  if (!active(entry) || entry.socket !== socket || entry.group !== group) return null;
  const welcome = "✅ Ya estás en el grupo de WhatsApp del clan.";
  if (!confirmation?.reply) return welcome;
  return added ? welcome + "\n\n" + confirmation.reply : confirmation.reply;
}

async function connect(entry) {
  const { state, saveCreds } = await useMultiFileAuthState(entry.directory);
  if (!active(entry)) return;
  const socket = makeWASocket({
    auth: state, logger: log, browser: Browsers.ubuntu("Chrome"), markOnlineOnConnect: false,
    syncFullHistory: false, shouldSyncHistoryMessage: () => false, defaultQueryTimeoutMs: 8000,
    cachedGroupMetadata: async jid => entry.metadata[jid]
  });
  entry.socket = socket;
  entry.state = "conectando";
  entry.qr = undefined;
  entry.saveChain = Promise.resolve();
  socket.ev.on("creds.update", () => {
    if (entry.socket === socket) entry.saveChain = entry.saveChain.catch(() => {}).then(saveCreds);
    entry.saveChain.catch(() => console.warn("No se pudo guardar una sesión de WhatsApp."));
  });
  socket.ev.on("connection.update", update => {
    (async () => {
      if (!active(entry) || entry.socket !== socket) return;
      if (update.qr) {
        const qr = await QRCode.toDataURL(update.qr, { width: 256, margin: 2 });
        if (entry.socket !== socket || entry.state === "conectado") return;
        entry.qr = qr;
        entry.state = "qr";
      }
      if (update.connection === "open") {
        entry.state = "conectado";
        entry.qr = undefined;
        entry.attempts = 0;
        entry.groupTime = 0;
      }
      if (update.connection === "close") {
        entry.state = "desconectado";
        entry.qr = undefined;
        const status = update.lastDisconnect?.error?.output?.statusCode;
        entry.closing = true;
        try {
          await entry.saveChain.catch(() => {});
          if (status === DisconnectReason.loggedOut) {
            await rm(entry.directory, { recursive: true, force: true });
          }
        } finally {
          entry.socket = null;
          entry.closing = false;
          entry.attempts += 1;
          entry.retry = Date.now() + (status === DisconnectReason.restartRequired ? 0 : Math.min(180000, 4000 * 2 ** Math.min(6, entry.attempts)));
        }
      }
      await publish(entry);
    })().catch(() => console.warn("No se pudo cambiar el estado de una sesión de WhatsApp."));
  });
  socket.ev.on("messages.upsert", async ({ messages, type }) => {
    if ((type !== "notify" && type !== "append") || !active(entry) || entry.socket !== socket) return;
    for (const message of messages) {
      const { id, remoteJid: chat, fromMe } = message.key;
      const group = chat && chat === entry.group ? chat : null;
      const self = isSelfChat(message.key, socket.user);
      const direct = self || (!fromMe && Boolean(contactIds(chat).phone || contactIds(chat).lid));
      if (!id || outboundIds.has(id) || (!group && !direct)) continue;
      const age = Date.now() - Number(message.messageTimestamp) * 1000;
      if (!Number.isFinite(age) || age > 120000 || (type === "append" && age > 15000)) continue;
      const input = messageInput(message.message, direct);
      if (!input) continue;
      const owners = contactIds(socket.user?.id, socket.user?.lid);
      const aliases = Object.entries(owners).map(([type, value]) => `${type}:${value}`);
      const account = owners.phone || owners.lid || entry.clan;
      const messageKeys = direct ? (aliases.length ? aliases : [account]).map(alias => `${alias}:${id}`) : [id];
      const seen = direct ? directSeen : entry.seen;
      if (messageKeys.some(messageKey => seen.has(messageKey))) continue;
      for (const messageKey of messageKeys) remember(seen, messageKey, direct ? 8000 : 400);
      const queue = direct ? directIncoming : entry.incoming;
      const chatKey = direct ? `${account}:${chat}` : chat;
      const previous = queue.get(chatKey) || Promise.resolve();
      const task = previous.catch(() => {}).then(async () => {
        try {
          if (!active(entry) || entry.socket !== socket || (group && entry.group !== group)) return;
          const sender = await identifySender(socket, message, group);
          const peers = direct ? sharedClans(socket) : undefined;
          const request = {
            clan: entry.clan, generation: entry.generation, group, ...input, message_id: id, ...sender,
            peer_clans: peers, route_shared: direct
          };
          if (direct && /^[!/]+recuperar\s+[A-Za-z0-9_-]{24}$/i.test(input.text)) {
            request.recovery_groups = [];
            for (const peer of new Set([entry.clan, ...peers])) {
              const target = sessions.get(peer);
              if (!target?.group || !target.socket || !active(target)) continue;
              const metadata = await target.socket.groupMetadata(target.group).catch(() => undefined);
              if (groupHasContact(metadata?.participants, sender)) request.recovery_groups.push(target.group);
            }
          }
          let result = await api("comando", request);
          const responding = direct && peers.includes(result.route) ? sessions.get(result.route) : entry;
          const replySocket = responding?.socket;
          if (!responding || !replySocket || !active(responding)) return;
          if (responding !== entry) {
            if (responding.state !== "conectado") return;
            result = await api("comando", { ...request, clan: responding.clan, generation: responding.generation });
          }
          const canReply = () => active(responding) && responding.socket === replySocket && (!group || responding.group === group);
          if (result.reply && canReply()) {
            let reply = direct ? await joinReply(responding, replySocket, chat, sender, request, result) : result.reply;
            if (!reply || !canReply()) return;
            const sendOptions = group ? { quoted: message } : {};
            const guide = direct && guidePaths.get(result.guide);
            if (direct && result.delay_ms) {
              await delay(Math.min(3000, Math.max(1000, result.delay_ms)));
            }
            if (!canReply()) return;
            if (result.followup && direct) {
              await sendReply(replySocket, chat, { text: reply }, sendOptions);
              await delay(1800);
              if (!canReply()) return;
              reply = result.followup;
            }
            let image;
            if (guide) {
              try {
                const media = await fetch(origin + guide, { signal: AbortSignal.timeout(3500), redirect: "error" });
                if (media.ok && media.headers.get("content-type") === "image/jpeg") image = Buffer.from(await media.arrayBuffer());
              } catch {
                // The plain text still explains the steps if the image is unavailable.
              }
            }
            if (!canReply()) return;
            if (image) {
              try {
                await sendReply(replySocket, chat, { image, caption: reply }, sendOptions);
                return;
              } catch {
                // Fall back to the text if WhatsApp rejects the image.
              }
            }
            await sendReply(replySocket, chat, { text: reply }, sendOptions);
          }
        } catch {
          console.warn("No se pudo responder una consulta de WhatsApp.");
        }
      });
      queue.set(chatKey, task);
      void task.finally(() => {
        if (queue.get(chatKey) === task) queue.delete(chatKey);
      });
    }
  });
  socket.ev.on("groups.update", () => { entry.groupTime = 0; });
}

async function publishQueued(entry, route) {
  const privateMessage = route === "sugerencias";
  if (!active(entry) || entry.state !== "conectado" || (!privateMessage && !entry.group)) return;
  const identity = { clan: entry.clan, generation: entry.generation };
  const { job } = await api(route, identity);
  if (!job) return;
  let success = false;
  const validDestination = privateMessage ? /^[1-9][0-9]{6,14}@s\.whatsapp\.net$/.test(job.destination)
    : entry.group === job.destination;
  if (active(entry) && entry.state === "conectado" && validDestination) {
    try {
      const content = { text: job.body };
      if (route === "avisos" && typeof job.mention === "string") {
        const metadata = entry.metadata?.[job.destination];
        const member = metadata?.participants?.find(({ id, phoneNumber, lid }) =>
          [id, phoneNumber, lid].includes(job.mention));
        if (member?.id && /^[0-9]{6,20}@(lid|s\.whatsapp\.net)$/.test(member.id)) {
          content.mentions = [member.id];
          content.text = "@" + member.id.split("@")[0] + " " + content.text;
        }
      }
      await sendReply(entry.socket, job.destination, content);
      success = true;
    } catch {
      console.warn("No se pudo publicar el aviso en WhatsApp.");
    }
  }
  await api(route, { ...identity, id: job.id, lease: job.lease, success });
}

async function update(info) {
  const clan = info.tag;
  let entry = sessions.get(clan);
  if (!entry) {
    entry = {
      clan, generation: info.wa_generation, directory: path.join(root, clan.slice(1) + "-" + info.wa_generation),
      socket: null, state: "conectando", groups: [], metadata: {}, groupTime: 0, attempts: 0, retry: 0,
      seen: new Set(), incoming: new Map(), saveChain: Promise.resolve()
    };
    sessions.set(clan, entry);
  }
  entry.group = info.wa_group;
  if (!entry.socket && !entry.closing && Date.now() >= entry.retry) {
    await connect(entry).catch(() => {
      entry.state = "desconectado";
      entry.retry = Date.now() + 30000;
      console.warn("No se pudo iniciar una sesión de WhatsApp.");
    });
  }
  if (entry.state === "conectado" && Date.now() >= entry.groupTime) {
    entry.groupTime = Date.now() + 60000;
    try {
      entry.metadata = await entry.socket.groupFetchAllParticipating();
      entry.groups = Object.values(entry.metadata).map(g => ({ id: g.id, name: g.subject }))
        .sort((a, b) => a.name.localeCompare(b.name));
    } catch {
      entry.groupTime = Date.now() + 15000;
    }
  }
  if (entry.state === "conectado" && Date.now() >= (entry.nextManaged || 0)) {
    entry.nextManaged = Date.now() + 60000;
    const task = await syncManagedGroup(entry, api, active).then(() => null, error => error);
    if (task) console.warn("La gestión del grupo de " + entry.clan + " no se pudo sincronizar.");
  }
  await publish(entry);
  if (Date.now() >= (entry.nextMission || 0)) {
    entry.nextMission = Date.now() + 20000;
    await Promise.all(["misiones", "avisos", "sugerencias"].map(route => publishQueued(entry, route).catch(() => {})));
  }
}

await mkdir(root, { recursive: true, mode: 0o700 });
console.log("Puente de WhatsApp en marcha.");
let failed = false;
let stopping = false;
for (const sig of ["SIGINT", "SIGTERM"]) process.once(sig, () => { stopping = true; });
while (!stopping) {
  try {
    const desired = (await api("sesiones")).filter(info => validTag.test(info.tag) && Number.isSafeInteger(info.wa_generation));
    const lookup = new Map(desired.map(info => [info.tag, info.wa_generation]));
    await Promise.all([...sessions.values()].filter(entry => lookup.get(entry.clan) !== entry.generation).map(stop));
    const keep = new Set(desired.map(info => info.tag.slice(1) + "-" + info.wa_generation));
    for (const item of await readdir(root, { withFileTypes: true })) {
      if (item.isDirectory() && /^[0289PYLQGRJCUV]{3,15}-\d+$/.test(item.name) && !keep.has(item.name)) {
        await rm(path.join(root, item.name), { recursive: true, force: true });
      }
    }
    await Promise.all(desired.map(update));
    failed = false;
  } catch {
    if (!failed) console.warn("No se pudo consultar la configuración del panel de WhatsApp.");
    failed = true;
  }
  await delay(5000);
}
for (const entry of sessions.values()) {
  entry.stopped = true;
  entry.socket?.end(undefined);
  await entry.saveChain.catch(() => {});
}
