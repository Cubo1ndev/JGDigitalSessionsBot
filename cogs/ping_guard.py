import logging
import re

import discord
from discord import app_commands
from discord.ext import commands

RULE_NAME = "No pings (bot)"
BLOCK_MESSAGE = "Please don't ping staff directly. Open a ticket instead and someone will help you."
REPLY_WARNING = "Please turn off the @ mention when replying to {names}. They prefer not to be pinged."
# ponytail: Discord allows 10 regex patterns per rule, one per user, so 10 protected users max.
# Merge them into a single `<@!?(id1|id2|...)>` pattern if you need more.
MAX_PROTECTED = 10
logger = logging.getLogger(__name__)


def pattern_for(user_id: int) -> str:
    return f"<@!?{user_id}>"


def ids_from_patterns(patterns: list[str]) -> set[int]:
    return {int(m.group(1)) for p in patterns if (m := re.fullmatch(r"<@!\?(\d+)>", p))}


class PingGuard(commands.GroupCog, name="noping"):
    """Blocks @mentions of protected users with AutoMod (before send) and warns on reply-pings."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.protected: dict[int, set[int]] = {}

    async def _find_rule(self, guild: discord.Guild) -> discord.AutoModRule | None:
        rules = await guild.fetch_automod_rules()
        return next((r for r in rules if r.name == RULE_NAME), None)

    async def _protected_ids(self, guild: discord.Guild) -> set[int]:
        if guild.id not in self.protected:
            try:
                rule = await self._find_rule(guild)
            except discord.HTTPException:
                rule = None
            self.protected[guild.id] = ids_from_patterns(rule.trigger.regex_patterns) if rule else set()
        return self.protected[guild.id]

    async def _save(self, guild: discord.Guild, ids: set[int]) -> None:
        rule = await self._find_rule(guild)
        patterns = [pattern_for(i) for i in sorted(ids)]
        trigger = discord.AutoModTrigger(type=discord.AutoModRuleTriggerType.keyword, regex_patterns=patterns)
        if not ids:
            if rule:
                await rule.delete(reason="No protected users left")
        elif rule:
            await rule.edit(trigger=trigger, reason="Update protected users")
        else:
            await guild.create_automod_rule(
                name=RULE_NAME,
                event_type=discord.AutoModRuleEventType.message_send,
                trigger=trigger,
                actions=[discord.AutoModRuleAction(custom_message=BLOCK_MESSAGE)],
                enabled=True,
                reason="Protect users from pings",
            )
        self.protected[guild.id] = ids

    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.command(name="add", description="Block messages that @mention this user")
    async def add(self, interaction: discord.Interaction, user: discord.Member) -> None:
        ids = set(await self._protected_ids(interaction.guild))
        if user.id in ids:
            await interaction.response.send_message(f"{user.mention} is already protected.", ephemeral=True)
            return
        if len(ids) >= MAX_PROTECTED:
            await interaction.response.send_message(
                f"At most {MAX_PROTECTED} users can be protected.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        await self._save(interaction.guild, ids | {user.id})
        await interaction.followup.send(
            f"Messages pinging {user.mention} are now blocked. "
            "Admins and members with Manage Server can still ping.",
            ephemeral=True,
        )

    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.command(name="remove", description="Allow @mentions of this user again")
    async def remove(self, interaction: discord.Interaction, user: discord.Member) -> None:
        ids = set(await self._protected_ids(interaction.guild))
        if user.id not in ids:
            await interaction.response.send_message(f"{user.mention} isn't protected.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await self._save(interaction.guild, ids - {user.id})
        await interaction.followup.send(f"{user.mention} can be pinged again.", ephemeral=True)

    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.command(name="list", description="Show users protected from pings")
    async def list_protected(self, interaction: discord.Interaction) -> None:
        ids = await self._protected_ids(interaction.guild)
        body = ", ".join(f"<@{i}>" for i in sorted(ids)) or "Nobody is protected."
        await interaction.response.send_message(body, ephemeral=True)

    async def cog_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        if isinstance(error, app_commands.MissingPermissions):
            message = "Only Discord server administrators can use this command."
        elif isinstance(getattr(error, "original", None), discord.Forbidden):
            message = "I need the **Manage Server** permission to manage AutoMod rules."
        else:
            logger.exception("noping command failed", exc_info=error)
            message = "Something went wrong. Please try again."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        # AutoMod already blocks typed mentions, so a protected user found here was pinged by a reply.
        if message.guild is None or message.author.bot or not message.mentions:
            return
        if isinstance(message.author, discord.Member) and message.author.guild_permissions.manage_guild:
            return
        protected = await self._protected_ids(message.guild)
        pinged = [u for u in message.mentions if u.id in protected and u.id != message.author.id]
        if not pinged:
            return
        try:
            await message.reply(
                REPLY_WARNING.format(names=", ".join(u.display_name for u in pinged)),
                delete_after=15,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            logger.warning("Could not warn about reply-ping in channel %s", message.channel.id)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PingGuard(bot))
