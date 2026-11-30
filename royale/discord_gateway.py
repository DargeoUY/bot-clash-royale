import asyncio
import logging
import os

import discord

from .player_verification import VERIFY_COMMANDS
from .platforms import ADMIN_COMMANDS, discord_interaction, interaction_message

LOG = logging.getLogger(__name__)


class Gateway(discord.Client):
    def __init__(self, store, config):
        member_events = os.getenv("DISCORD_MEMBER_EVENTS", "0") == "1"
        super().__init__(intents=discord.Intents(guilds=member_events, members=member_events),
                         member_cache_flags=discord.MemberCacheFlags.none(), chunk_guilds_at_startup=False,
                         status=discord.Status.online,
                         activity=discord.Game("Clash Royale"))
        self.store = store
        self.config = config

    async def on_ready(self):
        await self.change_presence(status=discord.Status.online, activity=discord.Game("Clash Royale"))
        LOG.info("Discord conectado. Presencia: Jugando a Clash Royale.")

    def member_channels(self, guild):
        with self.store.db() as db:
            if not db.execute("SELECT 1 FROM clans WHERE discord=?", (str(guild),)).fetchone():
                return {}
            return dict(db.execute("SELECT layout_key,discord_id FROM discord_layout WHERE guild=?", (str(guild),)))

    async def tell_members(self, member, key, message):
        if member.bot:
            return
        layout = await asyncio.to_thread(self.member_channels, member.guild.id)
        role = member.guild.get_role(int(layout.get("miembro", "0")))
        if key == "bienvenida" and role and not role.managed and role.permissions.value == 0:
            try:
                await member.add_roles(role, reason="Ingreso a la comunidad del clan")
            except discord.HTTPException:
                LOG.warning("No se pudo asignar el rol Miembro al ingresar.")
        if channel := member.guild.get_channel(int(layout.get(key, "0"))):
            name = discord.utils.escape_markdown(member.display_name)
            try:
                await channel.send(message.format(name=name), allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                LOG.warning("No se pudo enviar un mensaje de bienvenida o despedida.")

    async def on_member_join(self, member):
        await self.tell_members(member, "bienvenida",
                                "¡Bienvenido/a, {name}! En #como-registrarte encontrás cómo vincular tu jugador.")

    async def on_raw_member_remove(self, payload):
        guild = self.get_guild(payload.guild_id)
        if not guild or payload.user.bot:
            return
        layout = await asyncio.to_thread(self.member_channels, guild.id)
        if channel := guild.get_channel(int(layout.get("despedidas", "0"))):
            name = discord.utils.escape_markdown(payload.user.display_name)
            try:
                await channel.send(f"{name} salió del servidor.", allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                LOG.warning("No se pudo enviar un mensaje de despedida.")

    async def on_interaction(self, interaction):
        command = interaction.data or {}
        if interaction.type != discord.InteractionType.application_command:
            return
        if str(interaction.application_id) != self.config.get("discord_app"):
            return

        # Acknowledge administrative commands before waiting on SQLite.
        deferred = command.get("name") in (ADMIN_COMMANDS | VERIFY_COMMANDS)
        try:
            if deferred:
                await interaction.response.defer(ephemeral=True, thinking=True)
            event = {
                "id": str(interaction.id),
                "application_id": str(interaction.application_id),
                "guild_id": str(interaction.guild_id or ""),
                "channel_id": str(interaction.channel_id) if interaction.channel_id else None,
                "token": interaction.token,
                "member": {"permissions": str(interaction.permissions.value),
                           "user": {"id": str(interaction.user.id)}},
                "app_permissions": str(interaction.app_permissions.value),
                "data": command,
            }
            try:
                response = await asyncio.to_thread(discord_interaction, self.store, event, self.config)
            except Exception:
                LOG.error("No se pudo procesar una interacción de Discord.")
                response = interaction_message("Hubo un error interno. Volvé a intentar en unos segundos.", private=True)
            if response["type"] == 5:
                return  # The worker edits the original response when the job finishes.
            message = response["data"]
            kwargs = {"content": message.get("content"),
                      "embeds": [discord.Embed.from_dict(embed) for embed in message.get("embeds", [])],
                      "allowed_mentions": discord.AllowedMentions.none()}
            if deferred:
                await interaction.edit_original_response(**kwargs)
            else:
                await interaction.response.send_message(**kwargs, ephemeral=bool(message["flags"] & 64))
        except discord.HTTPException as error:
            LOG.warning("Discord rechazó una respuesta de comando (%s).", error.status)


def gateway_config(store):
    cfg = store.get_settings()
    return {key: cfg.get(key) for key in ("discord_token", "discord_app")}


async def maintain_gateway(store):
    while True:
        try:
            cfg = await asyncio.to_thread(gateway_config, store)
            if cfg["discord_token"] and cfg["discord_app"]:
                async with Gateway(store, cfg) as client:
                    await client.login(cfg["discord_token"])
                    if str(client.application_id) != cfg["discord_app"]:
                        LOG.error("El token y el ID de aplicación guardados corresponden a bots distintos.")
                    else:
                        connection = asyncio.create_task(client.connect(reconnect=True))
                        try:
                            while not connection.done():
                                done, _ = await asyncio.wait({connection}, timeout=10)
                                if done:
                                    break
                                if await asyncio.to_thread(gateway_config, store) != cfg:
                                    break
                        finally:
                            await client.close()
                            await connection
        except discord.LoginFailure:
            LOG.error("Discord rechazó el token del bot. Revisalo en Configuración.")
        except Exception as error:
            LOG.warning("La conexión a Discord se reintentará (%s).", type(error).__name__)
        await asyncio.sleep(10)


def run_gateway(store):
    asyncio.run(maintain_gateway(store))
