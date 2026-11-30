export function commandText(text, direct) {
  const trimmed = text.trim().slice(0, direct ? 1850 : 320);
  return direct || /^[!\/]\p{L}/u.test(trimmed) ? trimmed : null;
}

export function messageInput(content, direct) {
  const body = content?.ephemeralMessage?.message ?? content;
  const message = body?.viewOnceMessageV2?.message ?? body?.viewOnceMessage?.message ?? body;
  const attachment = direct && (message?.imageMessage ?? message?.videoMessage ?? message?.documentMessage);
  const text = commandText(message?.conversation || message?.extendedTextMessage?.text || attachment?.caption || "", direct);
  if (text) return { text };
  if (direct && (attachment || message?.audioMessage || message?.stickerMessage)) {
    return { text: "", media: message.audioMessage ? "audio" : "archivo" };
  }
  return null;
}

export function contactIds(...jids) {
  const ids = {};
  for (const jid of jids) {
    const match = /^([0-9]+)(?::[0-9]+)?@(s\.whatsapp\.net|lid)$/.exec(jid || "");
    if (match) ids[match[2] === "lid" ? "lid" : "phone"] = match[1];
  }
  return ids;
}

export function isSelfChat(key, owner) {
  if (!key.fromMe) return false;
  const primary = contactIds(key.remoteJid);
  if (!primary.phone && !primary.lid) return false;
  const account = contactIds(owner?.id, owner?.lid);
  const chat = contactIds(key.remoteJid, key.remoteJidAlt);
  return Boolean((account.phone && account.phone === chat.phone) || (account.lid && account.lid === chat.lid));
}

export function groupHasContact(participants, sender) {
  return Array.isArray(participants) && participants.some(participant => {
    const ids = contactIds(participant.id, participant.phoneNumber, participant.lid);
    return Boolean((sender.phone && ids.phone === sender.phone) || (sender.lid && ids.lid === sender.lid));
  });
}
