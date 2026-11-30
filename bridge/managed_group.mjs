import path from "node:path";
import { readFile, rename, writeFile, unlink } from "node:fs/promises";
import { contactIds } from "./whatsapp_input.mjs";

async function provision(entry, socket, request) {
  const journal = path.join(entry.directory, "managed-group.json");
  const saved = JSON.parse(await readFile(journal, "utf8").catch(error => {
    if (error.code !== "ENOENT") throw error;
    return "null";
  }));
  const plan = saved ? {create: true} : await request("prepare");
  if (!plan.create) return plan.group;
  let group = saved?.group;
  if (!group) {
    const marker = saved?.marker || `ClashBot ${entry.clan}`;
    if (!saved) {
      await writeFile(journal, JSON.stringify({marker}), {flag: "wx", mode: 0o600});
      group = (await socket.groupCreate(marker, [])).id;
    } else {
      const groups = Object.values(await socket.groupFetchAllParticipating());
      const owners = contactIds(socket.user?.id, socket.user?.lid);
      const matches = groups.filter(item => {
        const candidate = contactIds(item.owner, item.ownerPn);
        return item.subject === marker && ((owners.phone && owners.phone === candidate.phone) ||
          (owners.lid && owners.lid === candidate.lid));
      });
      if (matches.length !== 1) {
        throw new Error("No se pudo confirmar la creación anterior del grupo de " + entry.clan);
      }
      group = matches[0].id;
    }
    await writeFile(journal + ".tmp", JSON.stringify({group}), {mode: 0o600});
    await rename(journal + ".tmp", journal);
  }
  const result = await request("created", {group});
  await unlink(journal);
  return result.group;
}

async function participantPhone(socket, member) {
  const ids = contactIds(member.id, member.phoneNumber, member.lid);
  if (ids.phone) return ids.phone;
  if (!ids.lid) return null;
  const jid = await socket.signalRepository?.lidMapping?.getPNForLID(ids.lid + "@lid").catch(() => undefined);
  return contactIds(jid).phone;
}

export async function syncManagedGroup(entry, api, active) {
  const socket = entry.socket;
  const stillActive = () => active(entry) && entry.socket === socket;
  const request = (action, extra = {}) => api("gestionar-grupo", {
    clan: entry.clan, generation: entry.generation, action, ...extra
  });
  const group = await provision(entry, socket, request);
  if (!group || !stillActive()) return;
  if (entry.group && entry.group !== group) return;
  entry.group = group;
  if (entry.managedGroupListener !== socket) {
    entry.managedGroupListener = socket;
    socket.ev.on("group-participants.update", event => {
      if (!stillActive() || event.id !== group || event.action !== "remove") return;
      for (const member of event.participants || []) {
        const info = typeof member === "string" ? {id: member} : member;
        void participantPhone(socket, info).then(phone => phone && request("left", {group, phone})).catch(() => {});
      }
    });
  }
  const [settings, metadata] = await Promise.all([request("settings", {group}), socket.groupMetadata(group)]);
  if (!stillActive()) return;
  const owner = contactIds(socket.user?.id, socket.user?.lid);
  const admin = metadata.participants.some(member => {
    const ids = contactIds(member.id, member.phoneNumber, member.lid);
    return member.admin && ((owner.phone && owner.phone === ids.phone) || (owner.lid && owner.lid === ids.lid));
  });
  if (!admin) return;
  if (metadata.subject !== settings.name) await socket.groupUpdateSubject(group, settings.name);
  if ((metadata.desc || "") !== settings.description) await socket.groupUpdateDescription(group, settings.description);
  const revision = group + ":" + settings.revision;
  if (settings.photo && entry.photoRevision !== revision) {
    await socket.updateProfilePicture(group, Buffer.from(settings.photo, "base64"));
    entry.photoRevision = revision;
  }
  for (const member of metadata.participants) {
    if (!stillActive()) return;
    if (member.admin) continue;
    const phone = await participantPhone(socket, member);
    if (!phone) continue;
    const result = await request("check", {group, phone});
    if (!stillActive()) return;
    try {
      if (result.action === "promote") {
        await socket.groupParticipantsUpdate(group, [member.id], "promote");
      } else if (result.action === "warn") {
        const sent = await socket.sendMessage(phone + "@s.whatsapp.net", {
          text: `Para seguir en el grupo de ${settings.name}, registrate y vinculá este número en Mi cuenta. Tenés 30 minutos.\n${result.url}`
        });
        if (sent?.key?.id) await request("warned", {group, phone});
      } else if (result.action === "remove") {
        const current = await socket.groupMetadata(group);
        if (!current.participants.some(item => item.id === member.id && !item.admin) || !stillActive()) continue;
        if ((await request("check", {group, phone})).action !== "remove" || !stillActive()) continue;
        const removed = await socket.groupParticipantsUpdate(group, [member.id], "remove");
        if (removed.some(item => String(item.status) === "200")) await request("left", {group, phone});
      }
    } catch {
      console.warn("No se pudo aplicar una acción del grupo administrado de " + entry.clan);
    }
  }
}
