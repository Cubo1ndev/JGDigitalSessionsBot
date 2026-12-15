import logging

import discord
from discord import app_commands
from discord.ext import commands, tasks
from datetime import datetime, timedelta, timezone

import database
from checks import require_host_role
from session_logic import (
    parse_session_datetime,
    parse_teams,
    validate_max_players,
    has_room,
    can_manage_session,
    has_host_permission,
    is_image_attachment,
    is_session_host,
    normalize_server_code,
    build_join_url,
)

GREEN = discord.Color.green()
BLURPLE = discord.Color.blurple()
RED = discord.Color.red()
GREY = discord.Color.greyple()
FOOTER_TEXT = "Provided by JustGames Digital Team."
NO_MENTIONS = discord.AllowedMentions(
    everyone=False, users=False, roles=False, replied_user=False
)
logger = logging.getLogger(__name__)

STATUS_LABELS = {
    "fired": "Started — check your DMs!",
    "ended": "Ended — thanks for joining!",
    "cancelled": "Cancelled",
}


def add_brand_footer(content: str, context: str | None = None) -> str:
    footer_text = FOOTER_TEXT if context is None else f"{context} • {FOOTER_TEXT}"
    return f"{content}\n\n{footer_text}"


def format_mentions(user_ids: list[int], budget: int = 950) -> str:
    """Comma-separated mentions, cut off with '...and N more' past `budget` characters."""
    shown: list[str] = []
    length = 0
    for index, user_id in enumerate(user_ids):
        mention = f"<@{user_id}>"
        if length + len(mention) + 15 > budget:
            shown.append(f"...and {len(user_ids) - index} more")
            break
        shown.append(mention)
        length += len(mention) + 2
    return ", ".join(shown)


def build_player_list(
    player_ids: list[int],
    teams: list[dict] | None = None,
    player_teams: dict[int, int | None] | None = None,
) -> str:
    """The roster text: one comma-separated line, or a line per team when the session has teams."""
    if not teams:
        return format_mentions(player_ids) if player_ids else "*No players joined yet*"

    player_teams = player_teams or {}
    groups: dict[int | None, list[int]] = {}
    for user_id in player_ids:
        groups.setdefault(player_teams.get(user_id), []).append(user_id)
    budget = max(200, 1800 // len(teams))
    lines = []
    for team in teams:
        members = groups.pop(team["position"], [])
        lines.append(f"**{team['name']}** ({len(members)}/{team['slots']})")
        lines.append(format_mentions(members, budget) if members else "-# Open")
    leftover = [user_id for members in groups.values() for user_id in members]
    if leftover:
        lines.append(f"**No team** ({len(leftover)})")
        lines.append(format_mentions(leftover, budget))
    return "\n".join(lines)


def build_session_sections(
    session: dict,
    player_ids: list[int] | None = None,
    teams: list[dict] | None = None,
    player_teams: dict[int, int | None] | None = None,
) -> tuple[str, str, str, str]:
    if player_ids is None:
        player_ids = []
    start_dt = datetime.fromisoformat(session["start_time_utc"])
    status = session["status"]

    header = f"# {session['company_name']}"
    if session.get("host_name"):
        header += f"\n-# Hosted by {session['host_name']}"
    description = session.get("description") or "No description provided."

    if status == "pending":
        timestamp = int(start_dt.timestamp())
        schedule = f"Starts\n<t:{timestamp}:R> (<t:{timestamp}:F>)"
    else:
        schedule = f"Status\n{STATUS_LABELS[status]}"

    players = (
        f"Players ({len(player_ids)}/{session['max_players']})\n"
        f"{build_player_list(player_ids, teams, player_teams)}"
    )

    if session.get("logo_url"):
        description += f"\n\nLogo: {session['logo_url']}"
    return header, description, schedule, players


def build_session_content(
    session: dict,
    player_ids: list[int] | None = None,
    teams: list[dict] | None = None,
    player_teams: dict[int, int | None] | None = None,
) -> str:
    return "\n\n".join(build_session_sections(session, player_ids, teams, player_teams))


async def load_roster(session_id: int) -> tuple[list[int], list[dict], dict[int, int | None]]:
    """Returns (player ids in join order, the session's teams, user id -> team position)."""
    player_teams = await database.get_player_teams(session_id)
    teams = await database.get_session_teams(session_id)
    return list(player_teams), teams, player_teams


async def sync_session_thread_member(
    bot: commands.Bot,
    session: dict,
    user: discord.abc.User,
    add: bool,
) -> None:
    thread_id = session.get("thread_id")
    guild = bot.get_guild(int(session["guild_id"]))
    if not thread_id or guild is None:
        return
    thread = guild.get_thread(int(thread_id))
    if thread is None:
        return
    try:
        if add:
            await thread.add_user(user)
        else:
            await thread.remove_user(user)
    except discord.HTTPException:
        logger.warning(
            "Could not %s user %s %s thread %s",
            "add" if add else "remove",
            user.id,
            "to" if add else "from",
            thread_id,
        )


async def get_host_settings_session(
    interaction: discord.Interaction, session_id: int
) -> dict | None:
    session = await database.get_session(session_id)
    if session is None:
        await interaction.response.send_message("Session not found.", ephemeral=True)
        return None
    if not is_session_host(interaction.user.id, int(session["host_id"])):
        await interaction.response.send_message(
            "Only the session host can access these settings.", ephemeral=True
        )
        return None
    return session


def build_join_button(session: dict) -> discord.ui.Button | None:
    """Link button that opens the game straight into the session's server, if it has a server ID."""
    if not session.get("server_code"):
        return None
    return discord.ui.Button(
        label="Join Server", emoji="🎮", style=discord.ButtonStyle.link,
        url=build_join_url(session["server_code"]),
    )


def build_session_dm_view(
    title: str, sections: list[str], join_button: discord.ui.Button | None = None
) -> discord.ui.LayoutView:
    children: list[discord.ui.Item] = [discord.ui.TextDisplay(f"# {title}")]
    for section in sections:
        children.extend([
            discord.ui.Separator(spacing=discord.SeparatorSpacing.large),
            discord.ui.TextDisplay(section),
        ])
    if join_button is not None:
        children.append(discord.ui.ActionRow(join_button))
    view = discord.ui.LayoutView(timeout=180)
    view.add_item(discord.ui.Container(*children))
    return view


def build_start_dm_content(
    session: dict,
) -> tuple[str, list[str], discord.ui.Button | None]:
    join_button = build_join_button(session)
    if join_button is not None:
        return "Session Starting", [
            "The session is about to begin.\n\n"
            "**How to join**\n"
            "Press **Join Server** below. Roblox opens the game and puts you in the "
            f"queue for server **#{session['server_code']}**.\n\n"
            "Have fun!"
        ], join_button
    instructions = (
        "The session is about to begin.\n\n"
        "**How to join**\n"
        "1. Open the game.\n"
        "2. In the main menu, click **Servers**.\n"
    )
    if session.get("server_name"):
        instructions += (
            f"3. Search for server: **\"{session['server_name']}\"**\n"
        )
    else:
        instructions += f"3. Search for server: **\"{session['company_name']}\"**\n"
    instructions += "\nHave fun!"
    return "Session Starting", [instructions], None


def build_reminder_dm_content(session: dict) -> tuple[str, list[str]]:
    start_dt = datetime.fromisoformat(session["start_time_utc"])
    timestamp = int(start_dt.timestamp())
    return "Session Starting Soon", [
        f"Your **{session['company_name']}** session starts <t:{timestamp}:R>.",
        f"**Session details**\n{session.get('description') or 'No additional details provided.'}",
        "You will receive another message shortly with instructions on how to join.",
    ]


class EditServerModal(discord.ui.Modal, title="Change Server"):
    def __init__(self, session: dict, bot: commands.Bot) -> None:
        super().__init__()
        self.session_id = session["id"]
        self.bot = bot
        self.server_name = discord.ui.TextInput(
            label="Server Name / Location",
            placeholder="e.g. US East - Server 1",
            required=False,
            max_length=100,
            default=session.get("server_name") or None,
        )
        self.server_code = discord.ui.TextInput(
            label="Server ID (from the in-game server card)",
            placeholder="e.g. 3E5CB662",
            required=False,
            max_length=51,
            default=session.get("server_code") or None,
        )
        self.add_item(self.server_name)
        self.add_item(self.server_code)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        session = await get_host_settings_session(interaction, self.session_id)
        if session is None:
            return
        try:
            new_code = normalize_server_code(self.server_code.value)
        except ValueError as error:
            await interaction.response.send_message(f"⚠️ {error}", ephemeral=True)
            return

        new_server = self.server_name.value.strip()
        await database.update_session_server_name(self.session_id, new_server or None)
        await database.update_session_server_code(self.session_id, new_code or None)
        updated_session = await database.get_session(self.session_id)

        cog = self.bot.get_cog("session")
        if cog:
            status = updated_session["status"]
            view = SessionView(self.session_id) if status == "pending" else None
            await cog._update_message(updated_session, status, view)

        await interaction.response.send_message(
            f"✅ Server updated for session #{self.session_id}: "
            f"{new_server or 'no name'}, ID {('#' + new_code) if new_code else 'none (no join link)'}.",
            ephemeral=True,
        )


class EditTimeModal(discord.ui.Modal, title="Change Start Time (UTC)"):
    def __init__(self, session: dict, bot: commands.Bot) -> None:
        super().__init__()
        self.session_id = session["id"]
        self.bot = bot
        current = datetime.fromisoformat(session["start_time_utc"])
        now = datetime.now(timezone.utc)
        self.date = discord.ui.TextInput(max_length=10, default=f"{current:%Y-%m-%d}", placeholder="YYYY-MM-DD")
        self.time = discord.ui.TextInput(max_length=5, default=f"{current:%H:%M}", placeholder="18:30")
        self.add_item(labeled("Date", self.date, "Format: YYYY-MM-DD"))
        self.add_item(labeled(
            "Time (UTC, 24-hour)", self.time, f"Format: HH:MM. It's {now:%H:%M} UTC right now."
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        session = await get_host_settings_session(interaction, self.session_id)
        if session is None:
            return
        if session["status"] != "pending":
            await interaction.response.send_message(
                "This session has already started, so its time can't be changed.", ephemeral=True
            )
            return
        try:
            new_start = parse_session_datetime(self.date.value, self.time.value)
        except ValueError as error:
            await interaction.response.send_message(f"⚠️ {error}", ephemeral=True)
            return

        await database.update_session_start_time(self.session_id, new_start)
        updated_session = await database.get_session(self.session_id)
        cog = self.bot.get_cog("session")
        if cog:
            await cog._update_message(updated_session, "pending", SessionView(self.session_id))

        timestamp = int(new_start.timestamp())
        await interaction.response.send_message(
            f"✅ Session #{self.session_id} now starts <t:{timestamp}:F> (<t:{timestamp}:R>).",
            ephemeral=True,
        )


class EditLimitModal(discord.ui.Modal, title="Change Player Limit"):
    def __init__(self, session_id: int, bot: commands.Bot) -> None:
        super().__init__()
        self.session_id = session_id
        self.bot = bot

    max_players_input = discord.ui.TextInput(
        label="Maximum Players",
        placeholder="Enter new player limit",
        required=True,
        max_length=5,
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        session = await get_host_settings_session(interaction, self.session_id)
        if session is None:
            return

        try:
            val = int(self.max_players_input.value.strip())
            current_count = await database.count_players(self.session_id)
            val = validate_max_players(val, current_count=current_count)
        except ValueError as e:
            await interaction.response.send_message(str(e), ephemeral=True)
            return

        await database.update_session_max_players(self.session_id, val)
        updated_session = await database.get_session(self.session_id)

        cog = self.bot.get_cog("session")
        if cog:
            status = updated_session["status"]
            view = SessionView(self.session_id) if status == "pending" else None
            await cog._update_message(updated_session, status, view)

        await interaction.response.send_message(
            f"✅ Player limit updated to **{val}** for session #{self.session_id}.",
            ephemeral=True,
        )


class HostSettingsControlView(discord.ui.LayoutView):
    def __init__(
        self,
        session_id: int,
        bot: commands.Bot,
        session: dict,
        teams: list[dict] | None = None,
    ) -> None:
        super().__init__(timeout=180)
        self.session_id = session_id
        self.bot = bot
        self.teams = teams or []
        self.summary = discord.ui.TextDisplay(self._summary_text(session))
        limit_values = [1, 2, 4, 5, 8, 10, 12, 15, 20, 25, 30, 40, 50, 75, 100]
        if session["max_players"] not in limit_values:
            limit_values.append(session["max_players"])
            limit_values.sort()
        self.limit_select = discord.ui.Select(
            placeholder="Select a player limit",
            custom_id=f"session_limit:{session_id}",
            options=[
                discord.SelectOption(label=f"{value} players", value=str(value))
                for value in limit_values[:25]
            ],
        )
        self.limit_select.callback = self._limit_selected
        self.limit_row = discord.ui.ActionRow(self.limit_select)

        self.controls = discord.ui.ActionRow()
        self.server_button = discord.ui.Button(
            label="Change Server", emoji="🌐", style=discord.ButtonStyle.grey,
            custom_id=f"session_server:{session_id}",
        )
        self.time_button = discord.ui.Button(
            label="Change Time", emoji="🕒", style=discord.ButtonStyle.grey,
            custom_id=f"session_time:{session_id}",
        )
        self.custom_limit_button = discord.ui.Button(
            label="Custom Limit", emoji="✏️", style=discord.ButtonStyle.grey,
            custom_id=f"session_custom_limit:{session_id}",
        )
        self.cancel_button = discord.ui.Button(
            label="Cancel Session", style=discord.ButtonStyle.red,
            custom_id=f"session_cancel:{session_id}",
        )
        self.server_button.callback = self._change_server
        self.time_button.callback = self._change_time
        self.custom_limit_button.callback = self._change_limit
        self.cancel_button.callback = self._cancel_session
        self.controls.add_item(self.server_button)
        if session["status"] == "pending":
            self.controls.add_item(self.time_button)
        if not self.teams:
            self.controls.add_item(self.custom_limit_button)
        self.controls.add_item(self.cancel_button)

        children: list[discord.ui.Item] = [
            self.summary,
            discord.ui.Separator(spacing=discord.SeparatorSpacing.large),
        ]
        if not self.teams:
            children.extend([
                discord.ui.TextDisplay("Choose a common limit below, or use Custom Limit."),
                self.limit_row,
                discord.ui.Separator(spacing=discord.SeparatorSpacing.large),
            ])
        children.append(self.controls)
        self.add_item(discord.ui.Container(*children))

    def _summary_text(self, session: dict) -> str:
        text = (
            f"# Host Settings\n"
            f"**Session ID:** #{self.session_id}\n"
            f"**{session['company_name']}**\n"
            f"Starts: <t:{int(datetime.fromisoformat(session['start_time_utc']).timestamp())}:F>\n"
            f"Server: {session.get('server_name') or 'Not specified'}\n"
            f"Server ID: {('#' + session['server_code']) if session.get('server_code') else 'Not set (no join link)'}\n"
        )
        if self.teams:
            team_list = ", ".join(f"{team['name']} ({team['slots']})" for team in self.teams)
            return text + f"Teams: {team_list}\n-# Total players: {session['max_players']}"
        return text + f"Current player limit: {session['max_players']}"

    async def _change_server(self, interaction: discord.Interaction) -> None:
        session = await get_host_settings_session(interaction, self.session_id)
        if session is None:
            return
        modal = EditServerModal(session, self.bot)
        await interaction.response.send_modal(modal)

    async def _change_time(self, interaction: discord.Interaction) -> None:
        session = await get_host_settings_session(interaction, self.session_id)
        if session is None:
            return
        await interaction.response.send_modal(EditTimeModal(session, self.bot))

    async def _change_limit(self, interaction: discord.Interaction) -> None:
        if await get_host_settings_session(interaction, self.session_id) is None:
            return
        modal = EditLimitModal(self.session_id, self.bot)
        await interaction.response.send_modal(modal)

    async def _limit_selected(self, interaction: discord.Interaction) -> None:
        session = await get_host_settings_session(interaction, self.session_id)
        if session is None:
            return
        try:
            value = validate_max_players(
                int(self.limit_select.values[0]),
                current_count=await database.count_players(self.session_id),
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await database.update_session_max_players(self.session_id, value)
        updated_session = await database.get_session(self.session_id)
        cog = self.bot.get_cog("session")
        if cog:
            await cog._update_message(updated_session, updated_session["status"], SessionView(self.session_id))
        self.summary.content = self._summary_text(updated_session)
        await interaction.response.edit_message(view=self)
        await interaction.followup.send(
            f"Player limit updated to **{value}** for session #{self.session_id}.",
            ephemeral=True,
        )

    async def _cancel_session(self, interaction: discord.Interaction) -> None:
        session = await get_host_settings_session(interaction, self.session_id)
        if session is None:
            return
        if session["status"] != "pending":
            await interaction.response.send_message("That session is no longer pending.", ephemeral=True)
            return

        cog = self.bot.get_cog("session")
        if cog:
            await interaction.response.defer(ephemeral=True)
            await cog._cancel_session_internal(self.session_id)
            await interaction.followup.send(f"Session #{self.session_id} cancelled.", ephemeral=True)
        else:
            await interaction.response.send_message("Could not perform action.", ephemeral=True)

    async def on_error(
        self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item
    ) -> None:
        logger.exception("Host settings component failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "Something went wrong while updating session settings.", ephemeral=True
            )


def count_team_members(player_teams: dict[int, int | None], position: int) -> int:
    return sum(1 for team_position in player_teams.values() if team_position == position)


class TeamPickerView(discord.ui.LayoutView):
    """Private dropdown shown after pressing Join on a session that has teams."""

    def __init__(
        self,
        session_id: int,
        teams: list[dict],
        player_teams: dict[int, int | None],
        user_id: int,
    ) -> None:
        super().__init__(timeout=120)
        self.session_id = session_id
        self.teams = {team["position"]: team for team in teams}
        current = player_teams.get(user_id)
        options = []
        full_names = []
        for team in teams:
            taken = count_team_members(player_teams, team["position"])
            if team["position"] == current:
                continue
            if taken >= team["slots"]:
                full_names.append(team["name"])
                continue
            options.append(discord.SelectOption(
                label=team["name"],
                value=str(team["position"]),
                description=f"{taken}/{team['slots']} taken",
            ))
        self.has_choices = bool(options)

        if current is not None and current in self.teams:
            intro = f"You're on **{self.teams[current]['name']}**. Pick another team to switch."
        else:
            intro = "Pick the team you want to join."
        if full_names:
            intro += f"\n-# Full: {', '.join(full_names)}"
        self.status = discord.ui.TextDisplay(intro)
        children: list[discord.ui.Item] = [self.status]
        if options:
            self.select = discord.ui.Select(placeholder="Choose a team", options=options)
            self.select.callback = self._team_selected
            children.append(discord.ui.ActionRow(self.select))
        self.add_item(discord.ui.Container(*children))

    async def _team_selected(self, interaction: discord.Interaction) -> None:
        position = int(self.select.values[0])
        team_name = self.teams[position]["name"]
        session = await database.get_session(self.session_id)
        if session is None or session["status"] != "pending":
            await interaction.response.edit_message(
                view=build_notice_view("This session is no longer open.")
            )
            return
        result = await database.join_team(self.session_id, interaction.user.id, position)
        notices = {
            "joined": f"✅ You joined as **{team_name}**.",
            "switched": f"✅ You switched to **{team_name}**.",
            "same": f"You're already on **{team_name}**.",
            "full": f"**{team_name}** just filled up. Press Join again to pick another team.",
            "missing": "That team no longer exists. Press Join again.",
        }
        await interaction.response.edit_message(view=build_notice_view(notices[result]))
        if result == "joined":
            await sync_session_thread_member(interaction.client, session, interaction.user, add=True)
        if result in {"joined", "switched"}:
            cog = interaction.client.get_cog("session")
            if cog:
                await cog._update_message(session, "pending", SessionView(self.session_id))

    async def on_error(
        self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item
    ) -> None:
        logger.exception("Team picker failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "Something went wrong while joining. Please try again.", ephemeral=True
            )


def build_notice_view(text: str) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(discord.ui.TextDisplay(text)))
    return view


class SessionView(discord.ui.LayoutView):
    def __init__(
        self,
        session_id: int,
        show_controls: bool = True,
    ) -> None:
        super().__init__(timeout=None)
        self.session_id = session_id
        self.header = discord.ui.TextDisplay(f"# Session {session_id}")
        self.description = discord.ui.TextDisplay("No description provided.")
        self.schedule = discord.ui.TextDisplay("Starts\nNot scheduled")
        self.players = discord.ui.TextDisplay("Players (0/0)\nNo players joined yet.")
        children = [self.header, self.description, self.schedule, self.players]
        if show_controls:
            self.controls = discord.ui.ActionRow()
            self.join_button = discord.ui.Button(
                label="Join", emoji="📥", style=discord.ButtonStyle.grey,
                custom_id=f"session_join:{session_id}",
            )
            self.leave_button = discord.ui.Button(
                label="Leave", emoji="📤", style=discord.ButtonStyle.grey,
                custom_id=f"session_leave:{session_id}",
            )
            self.join_button.callback = self._join_button
            self.leave_button.callback = self._leave_button
            self.controls.add_item(self.join_button)
            self.controls.add_item(self.leave_button)
            children.extend([
                discord.ui.Separator(spacing=discord.SeparatorSpacing.large),
                self.controls,
            ])
        self.container = discord.ui.Container(*children)
        self.add_item(self.container)
        self.session_id_footer = discord.ui.TextDisplay(f"-# Session ID: {session_id}")
        self.container.add_item(self.session_id_footer)
    def set_session_content(
        self,
        session: dict,
        player_ids: list[int] | None = None,
        teams: list[dict] | None = None,
        player_teams: dict[int, int | None] | None = None,
    ) -> None:
        header, description, schedule, players = build_session_sections(
            session, player_ids, teams, player_teams
        )
        self.header.content = header
        self.description.content = description
        self.schedule.content = schedule
        self.players.content = players
        join_button = build_join_button(session)
        if join_button is not None and session["status"] in ("pending", "fired"):
            if hasattr(self, "controls"):
                self.controls.add_item(join_button)
            else:
                self.container.remove_item(self.session_id_footer)
                self.container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.large))
                self.container.add_item(discord.ui.ActionRow(join_button))
                self.container.add_item(self.session_id_footer)

    async def _join_button(self, interaction: discord.Interaction) -> None:
        session = await database.get_session(self.session_id)
        if session is None or session["status"] != "pending":
            await interaction.response.send_message("This session is no longer open.", ephemeral=True)
            return
        admin_role_id = await database.get_admin_role(interaction.guild_id)
        if admin_role_id is not None and any(role.id == admin_role_id for role in interaction.user.roles):
            if not await database.add_player(self.session_id, interaction.user.id, hidden=True):
                await interaction.response.send_message("You already joined this session.", ephemeral=True)
                return
            await sync_session_thread_member(interaction.client, session, interaction.user, add=True)
            await interaction.response.send_message(
                "Joined as a hidden admin — you don't count toward the limit or show on the roster.",
                ephemeral=True,
            )
            return
        player_ids, teams, player_teams = await load_roster(self.session_id)
        if teams:
            picker = TeamPickerView(self.session_id, teams, player_teams, interaction.user.id)
            if not picker.has_choices:
                message = (
                    "You already joined, and every other team is full."
                    if interaction.user.id in player_teams
                    else "Every team in this session is full."
                )
                await interaction.response.send_message(message, ephemeral=True)
                return
            await interaction.response.send_message(view=picker, ephemeral=True)
            return
        count = len(player_ids)
        if not has_room(count, session["max_players"]):
            await interaction.response.send_message("This session is full.", ephemeral=True)
            return
        added = await database.add_player(self.session_id, interaction.user.id)
        if not added:
            await interaction.response.send_message("You already joined this session.", ephemeral=True)
            return
        await sync_session_thread_member(interaction.client, session, interaction.user, add=True)
        self.set_session_content(session, *await load_roster(self.session_id))
        await interaction.response.edit_message(
            view=self,
            attachments=[],
            allowed_mentions=NO_MENTIONS,
        )

    async def _leave_button(self, interaction: discord.Interaction) -> None:
        session = await database.get_session(self.session_id)
        if session is None or session["status"] != "pending":
            await interaction.response.send_message("This session is no longer open.", ephemeral=True)
            return
        removed = await database.remove_player(self.session_id, interaction.user.id)
        if not removed:
            await interaction.response.send_message("You hadn't joined this session.", ephemeral=True)
            return
        await sync_session_thread_member(interaction.client, session, interaction.user, add=False)
        self.set_session_content(session, *await load_roster(self.session_id))
        await interaction.response.edit_message(
            view=self,
            attachments=[],
            allowed_mentions=NO_MENTIONS,
        )

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
        item: discord.ui.Item,
    ) -> None:
        logger.exception("Session component failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "Something went wrong while updating this session. Please try again.",
                ephemeral=True,
            )


class SessionDraft:
    """What the host has filled in so far on the /session host panel."""

    def __init__(self, default_host_name: str) -> None:
        self.company_name = ""
        self.description = ""
        self.host_name = default_host_name
        self.server_name = ""
        self.server_code = ""
        self.date_text = ""
        self.time_text = ""
        self.start_dt: datetime | None = None
        self.max_players: int | None = None
        self.teams: list[tuple[str, int]] = []
        self.logo_url: str | None = None

    @property
    def total_players(self) -> int | None:
        return sum(slots for _, slots in self.teams) if self.teams else self.max_players

    def missing_parts(self) -> list[str]:
        missing = []
        if not self.company_name or not self.description:
            missing.append("Details")
        if self.start_dt is None:
            missing.append("Start Time")
        if self.total_players is None:
            missing.append("Players")
        return missing


def labeled(text: str, component: discord.ui.Item, description: str | None = None) -> discord.ui.Label:
    return discord.ui.Label(text=text, description=description, component=component)


class SetupDetailsModal(discord.ui.Modal, title="Session Details"):
    def __init__(self, panel: "SessionSetupView") -> None:
        super().__init__()
        self.panel = panel
        draft = panel.draft
        self.company_name = discord.ui.TextInput(
            max_length=100, default=draft.company_name or None,
            placeholder="Flodo County Consolidated School District",
        )
        self.description = discord.ui.TextInput(
            style=discord.TextStyle.paragraph, max_length=1000,
            default=draft.description or None,
            placeholder="What players should know, such as roleplay or construction details",
        )
        self.host_name = discord.ui.TextInput(
            required=False, max_length=48, default=draft.host_name or None,
        )
        self.server_name = discord.ui.TextInput(
            required=False, max_length=100, default=draft.server_name or None,
            placeholder="e.g. US East - Server 1",
        )
        self.add_item(labeled("Company name", self.company_name, "What players search for in-game"))
        self.add_item(labeled("Description", self.description))
        self.add_item(labeled("Hosted by", self.host_name, "Name shown under the title"))
        self.server_code = discord.ui.TextInput(
            required=False, max_length=51, default=draft.server_code or None,
            placeholder="e.g. 3E5CB662",
        )
        self.add_item(labeled("Server name (optional)", self.server_name))
        self.add_item(labeled(
            "Server ID (optional)", self.server_code,
            "From the in-game server card. Adds a Join Server link.",
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        draft = self.panel.draft
        draft.company_name = self.company_name.value.strip()
        draft.description = self.description.value.strip()
        draft.host_name = self.host_name.value.strip() or interaction.user.display_name
        draft.server_name = self.server_name.value.strip()
        try:
            draft.server_code = normalize_server_code(self.server_code.value)
        except ValueError as error:
            await self.panel.refresh(interaction, error=str(error))
            return
        await self.panel.refresh(interaction)


class SetupTimeModal(discord.ui.Modal, title="Start Time (UTC)"):
    def __init__(self, panel: "SessionSetupView") -> None:
        super().__init__()
        self.panel = panel
        draft = panel.draft
        now = datetime.now(timezone.utc)
        self.date = discord.ui.TextInput(
            max_length=10, default=draft.date_text or None,
            placeholder=(now + timedelta(days=1)).strftime("%Y-%m-%d"),
        )
        self.time = discord.ui.TextInput(
            max_length=5, default=draft.time_text or None, placeholder="18:30",
        )
        self.add_item(labeled("Date", self.date, "Format: YYYY-MM-DD"))
        self.add_item(labeled(
            "Time (UTC, 24-hour)", self.time, f"Format: HH:MM. It's {now:%H:%M} UTC right now."
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        draft = self.panel.draft
        draft.date_text = self.date.value.strip()
        draft.time_text = self.time.value.strip()
        try:
            draft.start_dt = parse_session_datetime(draft.date_text, draft.time_text)
        except ValueError as error:
            draft.start_dt = None
            await self.panel.refresh(interaction, error=str(error))
            return
        await self.panel.refresh(interaction)


class SetupPlayersModal(discord.ui.Modal, title="Players & Teams"):
    def __init__(self, panel: "SessionSetupView") -> None:
        super().__init__()
        self.panel = panel
        draft = panel.draft
        self.teams = discord.ui.TextInput(
            style=discord.TextStyle.paragraph, required=False, max_length=600,
            default="\n".join(f"{name}: {slots}" for name, slots in draft.teams) or None,
            placeholder="Bus Driver: 20\nPolice: 5\nEMS: 5",
        )
        self.max_players = discord.ui.TextInput(
            required=False, max_length=4,
            default=str(draft.max_players) if draft.max_players and not draft.teams else None,
            placeholder="30",
        )
        self.add_item(labeled(
            "Teams (optional)", self.teams,
            "One per line as Name: slots. The total is added up for you.",
        ))
        self.add_item(labeled("Max players (only without teams)", self.max_players))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        draft = self.panel.draft
        try:
            teams = parse_teams(self.teams.value)
            max_text = self.max_players.value.strip()
            if teams:
                max_players = None
            elif max_text:
                if not max_text.isdigit():
                    raise ValueError("Max players must be a whole number.")
                max_players = validate_max_players(int(max_text))
            else:
                raise ValueError("Enter some teams, or a max player count for a session without teams.")
        except ValueError as error:
            await self.panel.refresh(interaction, error=str(error))
            return
        draft.teams = teams
        draft.max_players = max_players
        await self.panel.refresh(interaction)


class SetupLogoModal(discord.ui.Modal, title="Session Logo"):
    def __init__(self, panel: "SessionSetupView") -> None:
        super().__init__()
        self.panel = panel
        self.upload = discord.ui.FileUpload(min_values=1, max_values=1)
        self.add_item(labeled("Logo image", self.upload, "PNG, JPG, GIF or WebP"))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        logo = self.upload.values[0] if self.upload.values else None
        if logo is None or not is_image_attachment(logo.content_type):
            await self.panel.refresh(interaction, error="The logo must be an image file.")
            return
        self.panel.draft.logo_url = logo.url
        await self.panel.refresh(interaction)


class SessionSetupView(discord.ui.LayoutView):
    """The private panel /session host opens. Nothing is saved until the host presses Post."""

    def __init__(self, cog: "Session", host: discord.abc.User) -> None:
        super().__init__(timeout=900)
        self.cog = cog
        self.host_id = host.id
        self.draft = SessionDraft(getattr(host, "display_name", host.name))
        self.posted = False
        self.render()

    def render(self, error: str | None = None) -> None:
        self.clear_items()
        draft = self.draft
        if self.posted:
            return

        def mark(done: bool) -> str:
            return "✅" if done else "⬜"

        details = (
            f"**{draft.company_name}** · Hosted by {draft.host_name}"
            + (f" · Server: {draft.server_name}" if draft.server_name else "")
            + (f" · ID #{draft.server_code}" if draft.server_code else "")
            if draft.company_name else "Not set"
        )
        start = (
            f"<t:{int(draft.start_dt.timestamp())}:F> (<t:{int(draft.start_dt.timestamp())}:R>)"
            if draft.start_dt else "Not set"
        )
        if draft.teams:
            players = (
                ", ".join(f"{name} ({slots})" for name, slots in draft.teams)
                + f" · {draft.total_players} total"
            )
        elif draft.max_players:
            players = f"{draft.max_players} players, no teams"
        else:
            players = "Not set"
        summary = (
            "# Host a Session\n"
            "-# Fill in each part, then press Post Session. Only you can see this panel.\n\n"
            f"{mark(bool(draft.company_name and draft.description))} **Details** — {details}\n"
            f"{mark(draft.start_dt is not None)} **Start time** — {start}\n"
            f"{mark(draft.total_players is not None)} **Players** — {players}\n"
            f"{mark(draft.logo_url is not None)} **Logo** — {'Added' if draft.logo_url else 'Optional'}"
        )
        if error:
            summary += f"\n\n⚠️ {error}"

        edit_row = discord.ui.ActionRow()
        for label, emoji, modal in (
            ("Details", "📝", SetupDetailsModal),
            ("Start Time", "🕒", SetupTimeModal),
            ("Players & Teams", "👥", SetupPlayersModal),
            ("Logo", "🖼️", SetupLogoModal),
        ):
            button = discord.ui.Button(label=label, emoji=emoji, style=discord.ButtonStyle.grey)
            button.callback = self._opener(modal)
            edit_row.add_item(button)

        post_button = discord.ui.Button(
            label="Post Session", style=discord.ButtonStyle.green,
            disabled=bool(draft.missing_parts()),
        )
        post_button.callback = self._post
        discard_button = discord.ui.Button(label="Discard", style=discord.ButtonStyle.grey)
        discard_button.callback = self._discard
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(summary),
            discord.ui.Separator(spacing=discord.SeparatorSpacing.large),
            edit_row,
            discord.ui.ActionRow(post_button, discard_button),
        ))

    async def refresh(self, interaction: discord.Interaction, error: str | None = None) -> None:
        self.render(error)
        await interaction.response.edit_message(view=self)

    def _opener(self, modal_class: type[discord.ui.Modal]):
        async def open_modal(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(modal_class(self))
        return open_modal

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.host_id

    async def _discard(self, interaction: discord.Interaction) -> None:
        self.posted = True
        self.stop()
        await interaction.response.edit_message(view=build_notice_view("Session setup discarded."))

    async def _post(self, interaction: discord.Interaction) -> None:
        draft = self.draft
        missing = draft.missing_parts()
        if missing:
            await self.refresh(interaction, error=f"Still missing: {', '.join(missing)}.")
            return
        if draft.start_dt <= datetime.now(timezone.utc):
            draft.start_dt = None
            await self.refresh(interaction, error="That start time has already passed. Pick a new one.")
            return

        self.posted = True
        self.stop()
        await interaction.response.edit_message(view=build_notice_view("Posting session..."))
        session_id = await database.create_session(
            guild_id=interaction.guild_id,
            channel_id=interaction.channel_id,
            host_id=interaction.user.id,
            company_name=draft.company_name,
            max_players=draft.total_players,
            start_time_utc=draft.start_dt,
            description=draft.description,
            logo_url=draft.logo_url,
            server_name=draft.server_name or None,
            host_name=draft.host_name,
            server_code=draft.server_code or None,
        )
        if draft.teams:
            await database.set_session_teams(session_id, draft.teams)
        session = await database.get_session(session_id)
        view = SessionView(session_id)
        view.set_session_content(session, [], await database.get_session_teams(session_id), {})
        message = await interaction.channel.send(view=view, allowed_mentions=NO_MENTIONS)
        await database.set_session_message(session_id, message.id)
        await interaction.edit_original_response(view=build_notice_view(
            f"✅ Session **#{session_id}** posted. "
            f"Use `/session settings {session_id}` to manage it."
        ))

    async def on_error(
        self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item
    ) -> None:
        logger.exception("Session setup panel failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "Something went wrong with the setup panel. Please try again.", ephemeral=True
            )


class Session(commands.GroupCog, name="session"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._posts_refreshed = False
        self.check_due_sessions.start()

    async def cog_unload(self) -> None:
        self.check_due_sessions.cancel()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Redraw open session posts once per start, so older posts pick up the current layout."""
        if self._posts_refreshed:
            return
        self._posts_refreshed = True
        for session in await database.get_pending_sessions():
            try:
                await self._update_message(session, "pending", SessionView(session["id"]))
            except discord.HTTPException:
                logger.warning("Could not refresh the post for session %s", session["id"])

    @app_commands.command(name="hostrole", description="Set the role allowed to host sessions")
    @app_commands.describe(role="The role that can use /session host")
    @app_commands.checks.has_permissions(administrator=True)
    async def hostrole(self, interaction: discord.Interaction, role: discord.Role) -> None:
        await database.set_host_role(interaction.guild_id, role.id)
        await interaction.response.send_message(
            f"{role.mention} can now host sessions.", ephemeral=True
        )

    @app_commands.command(name="adminrole", description="Set the role that joins sessions hidden, or leave empty to turn it off")
    @app_commands.describe(role="Members with this role join sessions as hidden admins. Leave empty to turn hidden joining off")
    @app_commands.checks.has_permissions(administrator=True)
    async def adminrole(self, interaction: discord.Interaction, role: discord.Role | None = None) -> None:
        if role is None:
            await database.clear_admin_role(interaction.guild_id)
            await interaction.response.send_message(
                "Hidden admins are off. Everyone now joins sessions as a normal player.", ephemeral=True
            )
            return
        await database.set_admin_role(interaction.guild_id, role.id)
        await interaction.response.send_message(
            f"{role.mention} now joins sessions as hidden admins. Run `/session adminrole` with no role to turn this off.",
            ephemeral=True,
        )

    @app_commands.command(name="host", description="Open the panel to host a new session")
    @require_host_role()
    async def host(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            view=SessionSetupView(self, interaction.user), ephemeral=True
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not isinstance(message.channel, discord.Thread):
            return
        session = await database.get_session_by_thread_id(message.channel.id)
        if session is None or session["status"] not in {"pending", "fired"}:
            return
        player_ids = await database.get_players(session["id"])
        allowed_ids = {int(session["host_id"]), *player_ids}
        if message.author.id in allowed_ids:
            return
        try:
            await message.delete(reason="Only session attendees may post in this thread")
        except discord.HTTPException:
            logger.warning("Could not remove non-attendee message in thread %s", message.channel.id)

    async def _create_session_thread(self, session: dict) -> None:
        if session.get("thread_id") or not session.get("message_id"):
            return
        channel = self.bot.get_channel(int(session["channel_id"]))
        if channel is None:
            return
        try:
            await channel.fetch_message(int(session["message_id"]))
            thread = await channel.create_thread(
                name=f"{session['company_name']} Session #{session['id']}"[:100],
                auto_archive_duration=1440,
                type=discord.ChannelType.private_thread,
                invitable=False,
            )
            await database.set_session_thread(session["id"], thread.id)

            attendee_ids = {int(session["host_id"]), *await database.get_players(session["id"])}
            for user_id in attendee_ids:
                user = self.bot.get_user(user_id)
                if user is None:
                    try:
                        user = await self.bot.fetch_user(user_id)
                    except discord.HTTPException:
                        continue
                try:
                    await thread.add_user(user)
                except discord.HTTPException:
                    logger.warning("Could not add attendee %s to thread %s", user_id, thread.id)
        except discord.HTTPException:
            logger.exception("Could not create thread for session %s", session["id"])

    async def _cancel_session_internal(self, session_id: int) -> None:
        session = await database.get_session(session_id)
        if session is None or session["status"] != "pending":
            return

        await database.set_session_status(session_id, "cancelled")
        player_ids = await database.get_players(session_id)
        for user_id in player_ids:
            try:
                user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
                await user.send(view=build_session_dm_view(
                    "Session Cancelled",
                    [f"The **{session['company_name']}** session has been cancelled by the host."],
                ))
            except discord.Forbidden:
                pass

        await self._update_message(session, "cancelled", view=None)

    @app_commands.command(name="settings", description="Open the host settings for a session (host only)")
    @app_commands.describe(session_id="The ID of the session (shown at the bottom of the session post)")
    async def settings(self, interaction: discord.Interaction, session_id: int) -> None:
        session = await database.get_session(session_id)
        if session is None or session["guild_id"] != str(interaction.guild_id):
            await interaction.response.send_message("Session not found.", ephemeral=True)
            return
        if await get_host_settings_session(interaction, session_id) is None:
            return
        teams = await database.get_session_teams(session_id)
        view = HostSettingsControlView(session_id, interaction.client, session, teams)
        await interaction.response.send_message(view=view, ephemeral=True)

    @app_commands.command(name="cancel", description="Cancel a pending session")
    @app_commands.describe(session_id="The ID of the session to cancel")
    async def cancel(self, interaction: discord.Interaction, session_id: int) -> None:
        session = await database.get_session(session_id)
        if session is None or session["guild_id"] != str(interaction.guild_id):
            await interaction.response.send_message("Session not found.", ephemeral=True)
            return
        if session["status"] != "pending":
            await interaction.response.send_message("That session isn't pending.", ephemeral=True)
            return
        if not can_manage_session(
            is_administrator=interaction.user.guild_permissions.administrator,
            is_original_host=interaction.user.id == int(session["host_id"]),
        ):
            await interaction.response.send_message(
                "Only the host or an administrator can cancel this session.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        await self._cancel_session_internal(session_id)
        await interaction.followup.send(f"Session #{session_id} cancelled.", ephemeral=True)

    @app_commands.command(name="setlimit", description="Change the player limit for a session (host/admin only)")
    @app_commands.describe(session_id="The ID of the session", max_players="New maximum number of players")
    async def setlimit(self, interaction: discord.Interaction, session_id: int, max_players: int) -> None:
        session = await database.get_session(session_id)
        if session is None or session["guild_id"] != str(interaction.guild_id):
            await interaction.response.send_message("Session not found.", ephemeral=True)
            return
        if session["status"] != "pending":
            await interaction.response.send_message("Can only change limit for pending sessions.", ephemeral=True)
            return
        if not can_manage_session(
            is_administrator=interaction.user.guild_permissions.administrator,
            is_original_host=interaction.user.id == int(session["host_id"]),
        ):
            await interaction.response.send_message(
                "Only the host or an administrator can edit this session.", ephemeral=True
            )
            return

        if await database.get_session_teams(session_id):
            await interaction.response.send_message(
                "This session uses teams, so its limit is the total of the team slots.", ephemeral=True
            )
            return
        count = await database.count_players(session_id)
        try:
            val = validate_max_players(max_players, current_count=count)
        except ValueError as e:
            await interaction.response.send_message(str(e), ephemeral=True)
            return

        await database.update_session_max_players(session_id, val)
        updated_session = await database.get_session(session_id)
        await self._update_message(updated_session, updated_session["status"], view=SessionView(session_id))
        await interaction.response.send_message(
            f"✅ Player limit updated to **{val}** for session #{session_id}.", ephemeral=True
        )

    @app_commands.command(name="setserver", description="Change the server location for a session at any time (host/admin only)")
    @app_commands.describe(
        session_id="The ID of the session",
        server_name="New server name or location",
        server_id="In-game server ID (e.g. 3E5CB662) for the Join Server link",
    )
    async def setserver(
        self,
        interaction: discord.Interaction,
        session_id: int,
        server_name: str | None = None,
        server_id: str | None = None,
    ) -> None:
        session = await database.get_session(session_id)
        if session is None or session["guild_id"] != str(interaction.guild_id):
            await interaction.response.send_message("Session not found.", ephemeral=True)
            return
        if not can_manage_session(
            is_administrator=interaction.user.guild_permissions.administrator,
            is_original_host=interaction.user.id == int(session["host_id"]),
        ):
            await interaction.response.send_message(
                "Only the host or an administrator can edit this session.", ephemeral=True
            )
            return

        if server_name is None and server_id is None:
            await interaction.response.send_message(
                "Give a server name, a server ID, or both.", ephemeral=True
            )
            return
        try:
            new_code = normalize_server_code(server_id) if server_id is not None else None
        except ValueError as error:
            await interaction.response.send_message(f"⚠️ {error}", ephemeral=True)
            return

        changes = []
        if server_name is not None:
            await database.update_session_server_name(session_id, server_name.strip() or None)
            changes.append(f"name **\"{server_name.strip()}\"**")
        if new_code is not None:
            await database.update_session_server_code(session_id, new_code or None)
            changes.append(f"ID **#{new_code}**" if new_code else "ID cleared")
        updated_session = await database.get_session(session_id)
        status = updated_session["status"]
        view = SessionView(session_id) if status == "pending" else None
        await self._update_message(updated_session, status, view)
        await interaction.response.send_message(
            f"✅ Server {' and '.join(changes)} set for session #{session_id}.", ephemeral=True
        )

    @app_commands.command(name="players", description="View who has joined a session (host/admin only)")
    @app_commands.describe(session_id="The ID of the session to view")
    async def players(self, interaction: discord.Interaction, session_id: int) -> None:
        session = await database.get_session(session_id)
        if session is None or session["guild_id"] != str(interaction.guild_id):
            await interaction.response.send_message("Session not found.", ephemeral=True)
            return
        if not can_manage_session(
            is_administrator=interaction.user.guild_permissions.administrator,
            is_original_host=interaction.user.id == int(session["host_id"]),
        ):
            await interaction.response.send_message(
                "Only the host or an administrator can view this session's players.", ephemeral=True
            )
            return

        player_ids, teams, player_teams = await load_roster(session_id)
        if not player_ids and not teams:
            body = "No one has joined yet."
        else:
            body = build_player_list(player_ids, teams, player_teams)
        content = add_brand_footer(
            f"**Players — {session['company_name']} (Session #{session_id})**\n\n{body}",
            f"{len(player_ids)}/{session['max_players']} joined",
        )
        await interaction.response.send_message(content=content, ephemeral=True)

    @app_commands.command(name="hidden", description="View hidden admins in a session (host/admin only)")
    @app_commands.describe(session_id="The ID of the session to view")
    async def hidden(self, interaction: discord.Interaction, session_id: int) -> None:
        session = await database.get_session(session_id)
        if session is None or session["guild_id"] != str(interaction.guild_id):
            await interaction.response.send_message("Session not found.", ephemeral=True)
            return
        if not can_manage_session(
            is_administrator=interaction.user.guild_permissions.administrator,
            is_original_host=interaction.user.id == int(session["host_id"]),
        ):
            await interaction.response.send_message(
                "Only the host or an administrator can view this session's hidden admins.", ephemeral=True
            )
            return
        hidden_ids = await database.get_hidden_players(session_id)
        body = format_mentions(hidden_ids) if hidden_ids else "No hidden admins."
        await interaction.response.send_message(
            content=add_brand_footer(
                f"**Hidden admins — {session['company_name']} (Session #{session_id})**\n\n{body}"
            ),
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    @app_commands.command(name="list", description="List upcoming sessions in this server")
    async def list_sessions(self, interaction: discord.Interaction) -> None:
        sessions = await database.get_pending_sessions_for_guild(interaction.guild_id)
        if not sessions:
            await interaction.response.send_message("No upcoming sessions.", ephemeral=True)
            return

        lines = []
        for session in sessions:
            start_dt = datetime.fromisoformat(session["start_time_utc"])
            count = await database.count_players(session["id"])
            lines.append(
                f"**#{session['id']}** — {session['company_name']} — "
                f"<t:{int(start_dt.timestamp())}:R> — {count}/{session['max_players']}"
            )
        await interaction.response.send_message(
            content=add_brand_footer("**Upcoming Sessions**\n\n" + "\n".join(lines))
        )

    @app_commands.command(name="info", description="View details of a session")
    @app_commands.describe(session_id="The ID of the session to view")
    async def info(self, interaction: discord.Interaction, session_id: int) -> None:
        session = await database.get_session(session_id)
        if session is None or session["guild_id"] != str(interaction.guild_id):
            await interaction.response.send_message("Session not found.", ephemeral=True)
            return
        await interaction.response.send_message(
            content=build_session_content(session, *await load_roster(session_id)), ephemeral=True
        )

    @app_commands.command(name="show", description="Repost a session's Join/Leave message for everyone")
    @app_commands.describe(session_id="The ID of the session to show")
    async def show(self, interaction: discord.Interaction, session_id: int) -> None:
        session = await database.get_session(session_id)
        if session is None or session["guild_id"] != str(interaction.guild_id):
            await interaction.response.send_message("Session not found.", ephemeral=True)
            return
        roster = await load_roster(session_id)
        content = build_session_content(session, *roster)
        view = SessionView(session_id) if session["status"] == "pending" else None
        if view is not None:
            view.set_session_content(session, *roster)
        await interaction.response.send_message(
            content=content if view is None else None,
            view=view,
            allowed_mentions=NO_MENTIONS,
        )

    @app_commands.command(name="kick", description="Remove a player from a session (host/admin only)")
    @app_commands.describe(session_id="The ID of the session", user="The player to remove")
    async def kick(self, interaction: discord.Interaction, session_id: int, user: discord.Member) -> None:
        session = await database.get_session(session_id)
        if session is None or session["guild_id"] != str(interaction.guild_id):
            await interaction.response.send_message("Session not found.", ephemeral=True)
            return
        if not can_manage_session(
            is_administrator=interaction.user.guild_permissions.administrator,
            is_original_host=interaction.user.id == int(session["host_id"]),
        ):
            await interaction.response.send_message(
                "Only the host or an administrator can kick players from this session.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        removed = await database.remove_player(session_id, user.id)
        if not removed:
            await interaction.followup.send(
                f"{user.mention} hadn't joined this session.", ephemeral=True
            )
            return
        await sync_session_thread_member(self.bot, session, user, add=False)
        if session["status"] == "pending":
            await self._update_message(session, "pending", view=SessionView(session_id))
        await interaction.followup.send(
            f"Removed {user.mention} from session #{session_id}.", ephemeral=True
        )

    @app_commands.command(name="add", description="Add a player to a pending session (host/admin only)")
    @app_commands.describe(
        session_id="The ID of the session",
        user="The player to add",
        team="The team to put them on (only for sessions with teams)",
    )
    async def add(
        self,
        interaction: discord.Interaction,
        session_id: int,
        user: discord.Member,
        team: str | None = None,
    ) -> None:
        session = await database.get_session(session_id)
        if session is None or session["guild_id"] != str(interaction.guild_id):
            await interaction.response.send_message("Session not found.", ephemeral=True)
            return
        if session["status"] != "pending":
            await interaction.response.send_message("Can only add players to pending sessions.", ephemeral=True)
            return
        if not can_manage_session(
            is_administrator=interaction.user.guild_permissions.administrator,
            is_original_host=interaction.user.id == int(session["host_id"]),
        ):
            await interaction.response.send_message(
                "Only the host or an administrator can force players into this session.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        teams = await database.get_session_teams(session_id)
        if teams:
            chosen = next(
                (t for t in teams if team and (t["name"].lower() == team.strip().lower() or str(t["position"]) == team)),
                None,
            )
            if chosen is None:
                names = ", ".join(t["name"] for t in teams)
                await interaction.followup.send(
                    f"Pick a team for {user.mention} with the `team` option: {names}.", ephemeral=True
                )
                return
            result = await database.join_team(session_id, user.id, chosen["position"])
            if result in {"full", "same", "missing"}:
                notices = {
                    "full": f"**{chosen['name']}** is full.",
                    "same": f"{user.mention} is already on **{chosen['name']}**.",
                    "missing": "That team no longer exists.",
                }
                await interaction.followup.send(notices[result], ephemeral=True)
                return
            done = (
                f"{'Moved' if result == 'switched' else 'Added'} {user.mention} "
                f"to **{chosen['name']}** in session #{session_id}."
            )
        else:
            count = await database.count_players(session_id)
            if not has_room(count, session["max_players"]):
                await interaction.followup.send("This session is full.", ephemeral=True)
                return
            if not await database.add_player(session_id, user.id):
                await interaction.followup.send(
                    f"{user.mention} is already in this session.", ephemeral=True
                )
                return
            result = "joined"
            done = f"Added {user.mention} to session #{session_id}."

        if result == "joined":
            await sync_session_thread_member(self.bot, session, user, add=True)
        await self._update_message(session, "pending", view=SessionView(session_id))
        await interaction.followup.send(done, ephemeral=True)

    @add.autocomplete("team")
    async def add_team_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        session_id = getattr(interaction.namespace, "session_id", None)
        if not isinstance(session_id, int):
            return []
        teams = await database.get_session_teams(session_id)
        return [
            app_commands.Choice(name=t["name"], value=t["name"])
            for t in teams if current.lower() in t["name"].lower()
        ][:25]

    @app_commands.command(name="start", description="Force a pending session to start now (host/admin only)")
    @app_commands.describe(session_id="The ID of the session to start")
    async def start(self, interaction: discord.Interaction, session_id: int) -> None:
        session = await database.get_session(session_id)
        if session is None or session["guild_id"] != str(interaction.guild_id):
            await interaction.response.send_message("Session not found.", ephemeral=True)
            return
        if session["status"] != "pending":
            await interaction.response.send_message("That session isn't pending.", ephemeral=True)
            return
        if not can_manage_session(
            is_administrator=interaction.user.guild_permissions.administrator,
            is_original_host=interaction.user.id == int(session["host_id"]),
        ):
            await interaction.response.send_message(
                "Only the host or an administrator can start this session.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        await self._fire_session(session)
        await interaction.followup.send(f"Session #{session_id} started.", ephemeral=True)

    @app_commands.command(name="end", description="End an active session (host/admin only)")
    @app_commands.describe(session_id="The ID of the session to end")
    async def end(self, interaction: discord.Interaction, session_id: int) -> None:
        session = await database.get_session(session_id)
        if session is None or session["guild_id"] != str(interaction.guild_id):
            await interaction.response.send_message("Session not found.", ephemeral=True)
            return
        if session["status"] != "fired":
            await interaction.response.send_message("That session isn't currently active.", ephemeral=True)
            return
        if not can_manage_session(
            is_administrator=interaction.user.guild_permissions.administrator,
            is_original_host=interaction.user.id == int(session["host_id"]),
        ):
            await interaction.response.send_message(
                "Only the host or an administrator can end this session.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        player_ids = await database.get_players(session_id)
        for user_id in player_ids:
            try:
                user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
                await user.send(view=build_session_dm_view(
                    "Session Complete",
                    [f"Thanks for joining the **{session['company_name']}** session."],
                ))
            except discord.Forbidden:
                pass
        await database.set_session_status(session_id, "ended")
        await self._update_message(session, "ended", view=None)
        await interaction.followup.send(f"Session #{session_id} ended.", ephemeral=True)

    @app_commands.command(name="active", description="List currently running sessions in this server")
    async def active(self, interaction: discord.Interaction) -> None:
        sessions = await database.get_active_sessions_for_guild(interaction.guild_id)
        if not sessions:
            await interaction.response.send_message("No active sessions right now.", ephemeral=True)
            return

        lines = []
        for session in sessions:
            count = await database.count_players(session["id"])
            lines.append(
                f"**#{session['id']}** — {session['company_name']} — {count}/{session['max_players']} joined"
            )
        await interaction.response.send_message(
            content=add_brand_footer("**Active Sessions**\n\n" + "\n".join(lines))
        )

    @app_commands.command(name="help", description="Show the /session commands available to you")
    async def help_command(self, interaction: discord.Interaction) -> None:
        is_admin = interaction.user.guild_permissions.administrator
        host_role_id = await database.get_host_role(interaction.guild_id)
        is_host = has_host_permission(
            is_administrator=is_admin,
            member_role_ids={role.id for role in interaction.user.roles},
            host_role_id=host_role_id,
        )

        sections = [
            "**Session Commands**",
            "",
            "**Everyone**\n"
                "`/session list` — list upcoming sessions\n"
                "`/session active` — list currently running sessions\n"
                "`/session info <id>` — view a session's details\n"
                "`/session show <id>` — repost a session's Join/Leave message\n"
                "`/session help` — show this message",
        ]
        if is_host:
            sections.extend([
                "**Host**\n"
                    "`/session host` — open the panel to host a new session\n"
                    "`/session settings <id>` — open a session's host settings\n"
                    "`/session cancel <id>` — cancel a pending session\n"
                    "`/session setlimit <id> <limit>` — change player limit\n"
                    "`/session setserver <id> [server_name] [server_id]` — change server name or ID\n"
                    "`/session start <id>` — force a pending session to start now\n"
                    "`/session end <id>` — end an active session\n"
                    "`/session players <id>` — view who joined a session\n"
                    "`/session hidden <id>` — view hidden admins in a session\n"
                    "`/session kick <id> <user>` — remove a player from a session\n"
                    "`/session add <id> <user> [team]` — add a player to a session",
            ])
        if is_admin:
            sections.extend([
                "**Admin**\n`/session hostrole <role>` — set the role allowed to host sessions\n"
                "`/session adminrole [role]` — set the role that joins sessions hidden (no role turns it off)"
            ])
        await interaction.response.send_message(
            content=add_brand_footer("\n\n".join(sections)), ephemeral=True
        )

    @hostrole.error
    async def hostrole_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message(
                "Only Discord server administrators can use this command.", ephemeral=True
            )

    adminrole.error(hostrole_error)

    @host.error
    async def host_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        if isinstance(error, app_commands.CheckFailure):
            await interaction.response.send_message(
                "You don't have permission to host sessions.", ephemeral=True
            )

    async def _update_message(self, session: dict, status: str, view: discord.ui.View | None) -> None:
        if not session["message_id"]:
            return
        channel = self.bot.get_channel(int(session["channel_id"]))
        if channel is None:
            return
        try:
            message = await channel.fetch_message(int(session["message_id"]))
        except discord.NotFound:
            return
        roster = await load_roster(session["id"])
        updated_session = {**session, "status": status}
        if isinstance(view, SessionView):
            view.set_session_content(updated_session, *roster)
        elif view is None:
            view = SessionView(session["id"], show_controls=False)
            view.set_session_content(updated_session, *roster)
        await message.edit(
            view=view,
            attachments=[],
            allowed_mentions=NO_MENTIONS,
        )

    async def _send_session_dm(
        self, session: dict, notification: tuple[str, list[str]]
    ) -> bool:
        player_ids = await database.get_players(session["id"])
        if not player_ids:
            return False

        sent = False
        for user_id in player_ids:
            try:
                user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
                await user.send(view=build_session_dm_view(*notification))
            except discord.Forbidden:
                logger.warning("Cannot DM user %s for session %s", user_id, session["id"])
            except discord.HTTPException:
                logger.exception("Discord rejected DM for user %s in session %s", user_id, session["id"])
            else:
                sent = True
        return sent

    async def _send_reminder_dm(self, session: dict) -> None:
        if await self._send_session_dm(session, build_reminder_dm_content(session)):
            await database.mark_session_reminder_sent(session["id"])
            session["reminder_sent"] = 1

    async def _send_start_dm(self, session: dict) -> None:
        if await self._send_session_dm(session, build_start_dm_content(session)):
            await database.mark_session_start_dm_sent(session["id"])
            session["start_dm_sent"] = 1

    async def _fire_session(self, session: dict) -> None:
        await self._create_session_thread(session)
        if not session.get("start_dm_sent"):
            await self._send_start_dm(session)
        await database.set_session_status(session["id"], "fired")
        await self._update_message(session, "fired", view=None)

    @tasks.loop(seconds=20)
    async def check_due_sessions(self) -> None:
        now = datetime.now(timezone.utc)
        for session in await database.get_pending_sessions():
            try:
                start_dt = datetime.fromisoformat(session["start_time_utc"])
                seconds_until_start = (start_dt - now).total_seconds()

                if not session.get("reminder_sent") and seconds_until_start <= timedelta(minutes=30).total_seconds():
                    await self._send_reminder_dm(session)
                if seconds_until_start <= timedelta(minutes=10).total_seconds():
                    await self._create_session_thread(session)
                if not session.get("start_dm_sent") and seconds_until_start <= timedelta(minutes=5).total_seconds():
                    await self._send_start_dm(session)
                if seconds_until_start <= 0:
                    await self._fire_session(session)
            except Exception:
                logger.exception("Failed to process session %s notifications", session.get("id"))

    @check_due_sessions.before_loop
    async def before_check_due_sessions(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Session(bot))
