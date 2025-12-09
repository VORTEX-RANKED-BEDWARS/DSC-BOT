"""Discord autorole bot.

This bot assigns the configured role to every new member who joins the
specified guild. It also exposes a manual command for administrators to
re-assign the autorole to all members.
"""
from __future__ import annotations
import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Literal, Sequence, Tuple

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv


load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s %(name)s: %(message)s",
)
LOGGER = logging.getLogger("autorole")

_config: BotConfig | None = None

DEFAULT_CONFIG = {
    "guild_id": 1443680950952394784,
    "role_id": 1444126866746245253,
    "welcome_channel_id": 1444126854553403442,
    "support_channel_id": 1444126841811112006,
    "support_team_role_id": 1444995538054418452,
    "application_channel_id": None,
    "application_team_role_id": None,
}

BRAND_NAME = "PvPHeroes | VRBW"

try:
    GUILD_SCOPE_ID = int(os.environ.get("DISCORD_GUILD_ID", "0")) or DEFAULT_CONFIG["guild_id"]
except ValueError:
    GUILD_SCOPE_ID = DEFAULT_CONFIG["guild_id"]
GUILD_OBJECT = discord.Object(id=GUILD_SCOPE_ID)
_TREE_SYNCED = False
_SELF_ROLE_VIEWS_REGISTERED = False

DATA_DIR = Path("data")
WARNINGS_FILE = DATA_DIR / "warnings.json"
TICKET_STATE_FILE = DATA_DIR / "tickets.json"

FORBIDDEN_WORDS = [
    "nga",
    "ngr",
    "nigga",
    "nigger",
    "n1gger",
    "n1gga",
    "n!gger",
    "n!gga",
    "retard",
    "fucking",
]

FORBIDDEN_MESSAGE = (
    "Your message was removed because it contained language that violates our guidelines."
)

TICKET_CATEGORY_NAME = "🎫︱Tickets"
TICKET_CHANNEL_NAME = "🎫︱ticket-desk"
APPLICATION_CATEGORY_NAME = "📝︱Applications"
APPLICATION_CHANNEL_NAME = "📝︱apply-here"
IMPORTANT_CATEGORY_NAME = "📌︱Important"
IMPORTANT_CHANNEL_NAME = "📌︱important"
COMMUNITY_CATEGORY_NAME = "💬︱Community"
COMMUNITY_CHANNEL_BLUEPRINT: Sequence[Tuple[str, str]] = (
    ("👋︱welcome", "Say hi and grab your roles."),
    ("💬︱general-chat", "General conversation for the community."),
    ("📣︱announcements", "Official updates from staff."),
)
APPLICATION_TYPES: Tuple[Tuple[str, str, str], ...] = (
    ("staff", "Staff", "Moderation & in-game support"),
    ("creator", "Content Creator", "Share PvP content with the community"),
    ("builder", "Builder", "Design arenas, hubs, and sky-islands"),
    ("supporter", "Supporter", "Community evangelists & helpers"),
    (
        "developer",
        "Developer",
        "Backend/frontend, plugins, and infrastructure builders",
    ),
)
APPLICATION_TYPE_LOOKUP = {
    key: {"label": label, "description": description}
    for key, label, description in APPLICATION_TYPES
}

def _load_warning_store() -> Dict[str, Dict[str, List[dict[str, Any]]]]:
    DATA_DIR.mkdir(exist_ok=True)
    if WARNINGS_FILE.exists():
        try:
            with WARNINGS_FILE.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
                if isinstance(data, dict):
                    return data  # type: ignore[return-value]
        except json.JSONDecodeError as exc:
            LOGGER.warning("Failed to parse warnings file: %s", exc)
    return {}


_WARNINGS: Dict[str, Dict[str, List[dict[str, Any]]]] = _load_warning_store()


def _save_warning_store() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    with WARNINGS_FILE.open("w", encoding="utf-8") as handle:
        json.dump(_WARNINGS, handle, indent=2)


def _default_ticket_state() -> dict[str, Any]:
    return {"panels": {}, "tickets": {}}


def _load_ticket_state() -> dict[str, Any]:
    DATA_DIR.mkdir(exist_ok=True)
    if TICKET_STATE_FILE.exists():
        try:
            with TICKET_STATE_FILE.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
                if isinstance(data, dict):
                    return _normalize_ticket_state(data)  # type: ignore[return-value]
        except json.JSONDecodeError as exc:
            LOGGER.warning("Failed to parse ticket store: %s", exc)
    return _default_ticket_state()


def _normalize_ticket_state(store: dict[str, Any]) -> dict[str, Any]:
    panels = store.setdefault("panels", {})
    tickets = store.setdefault("tickets", {})
    if not isinstance(panels, dict):
        panels = {}
        store["panels"] = panels
    if not isinstance(tickets, dict):
        tickets = {}
        store["tickets"] = tickets
    for guild_id, panel in list(panels.items()):
        if not isinstance(panel, dict):
            panels[guild_id] = {}
    for guild_id, bucket in tickets.items():
        if not isinstance(bucket, dict):
            tickets[guild_id] = {"threads": {}}
            bucket = tickets[guild_id]
        threads = bucket.setdefault("threads", {})
        if not isinstance(threads, dict):
            bucket["threads"] = {}
            threads = bucket["threads"]
        for thread_id, entry in list(threads.items()):
            if not isinstance(entry, dict):
                entry = {}
                threads[thread_id] = entry
            entry.setdefault("ticket_type", "support")
            entry.setdefault("status", "closed")
    return store


_TICKET_STATE: dict[str, Any] = _load_ticket_state()


def _save_ticket_state() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    with TICKET_STATE_FILE.open("w", encoding="utf-8") as handle:
        json.dump(_TICKET_STATE, handle, indent=2)


def _coerce_int_id(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def _ticket_panel_store(guild_id: int) -> dict[str, Any]:
    panels = _TICKET_STATE.setdefault("panels", {})
    panel = panels.setdefault(str(guild_id), {})
    if not isinstance(panel, dict):
        panel = {}
        panels[str(guild_id)] = panel
    return panel


def _ticket_thread_store(guild_id: int) -> Dict[str, Any]:
    tickets = _TICKET_STATE.setdefault("tickets", {})
    guild_bucket = tickets.setdefault(str(guild_id), {})
    if not isinstance(guild_bucket, dict):
        guild_bucket = {}
        tickets[str(guild_id)] = guild_bucket
    threads = guild_bucket.setdefault("threads", {})
    if not isinstance(threads, dict):
        guild_bucket["threads"] = {}
        threads = guild_bucket["threads"]
    return threads


def _find_open_ticket_for_user(
    guild_id: int, user_id: int, ticket_type: TicketType | None = None
) -> tuple[str, dict[str, Any]] | None:
    threads = _ticket_thread_store(guild_id)
    for thread_id, entry in threads.items():
        if entry.get("user_id") == user_id and entry.get("status") == "open":
            if ticket_type and entry.get("ticket_type", "support") != ticket_type:
                continue
            return thread_id, entry
    return None


def _get_ticket_entry_by_thread(
    guild_id: int, thread_id: int | str
) -> dict[str, Any] | None:
    threads = _ticket_thread_store(guild_id)
    return threads.get(str(thread_id))


def _record_ticket_open(
    guild_id: int, thread_id: int, user_id: int, ticket_type: TicketType
) -> dict[str, Any]:
    threads = _ticket_thread_store(guild_id)
    entry = {
        "thread_id": thread_id,
        "user_id": user_id,
        "status": "open",
        "opened_at": datetime.utcnow().isoformat() + "Z",
        "closed_at": None,
        "closed_by": None,
        "close_reason": None,
        "ticket_type": ticket_type,
    }
    threads[str(thread_id)] = entry
    _save_ticket_state()
    return entry


def _record_ticket_closed(
    guild_id: int,
    thread_id: int,
    *,
    closed_by: int,
    reason: str | None = None,
) -> None:
    entry = _get_ticket_entry_by_thread(guild_id, thread_id)
    if not entry:
        return
    entry["status"] = "closed"
    entry["closed_at"] = datetime.utcnow().isoformat() + "Z"
    entry["closed_by"] = closed_by
    entry["close_reason"] = reason
    _save_ticket_state()


async def _create_ticket_thread(
    guild: discord.Guild,
    member: discord.Member,
    *,
    ticket_type: TicketType,
) -> tuple[discord.Thread | None, str | None]:
    channel = await _resolve_ticket_parent_channel(guild, ticket_type)
    if channel is None:
        label = _ticket_type_display(ticket_type).capitalize()
        return None, f"{label}s are not configured yet. Please ask an admin to run /setup."
    existing = _find_open_ticket_for_user(
        guild.id, member.id, ticket_type=ticket_type
    )
    if existing:
        thread_id, _ = existing
        thread = await _fetch_ticket_thread(guild, int(thread_id))
        if thread:
            return (
                None,
                f"You already have an open {_ticket_type_display(ticket_type)}: {thread.mention}",
            )
        _record_ticket_closed(
            guild.id,
            int(thread_id),
            closed_by=bot.user.id if bot.user else 0,
            reason=f"{_ticket_type_display(ticket_type).capitalize()} missing (auto cleanup)",
        )
    try:
        thread = await channel.create_thread(
            name=_format_ticket_thread_name(member),
            type=discord.ChannelType.private_thread,
            auto_archive_duration=10080,
            invitable=False,
            reason=f"{_ticket_type_display(ticket_type).capitalize()} opened by {member}",
        )
    except discord.HTTPException as exc:
        LOGGER.error("Failed to create %s for %s: %s", ticket_type, member, exc)
        return (
            None,
            "I could not start that ticket thread. Please contact the moderators directly.",
        )
    try:
        await thread.add_user(member)
    except discord.HTTPException as exc:
        LOGGER.warning("Failed adding %s to ticket %s: %s", member, thread.id, exc)
    _record_ticket_open(guild.id, thread.id, member.id, ticket_type)
    return thread, None


def _record_warning(
    guild_id: int,
    user_id: int,
    moderator_id: int,
    reason: str,
) -> int:
    guild_key = str(guild_id)
    user_key = str(user_id)
    entry = {
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "moderator_id": moderator_id,
        "reason": reason,
    }
    guild_warnings = _WARNINGS.setdefault(guild_key, {})
    user_warnings = guild_warnings.setdefault(user_key, [])
    user_warnings.append(entry)
    _save_warning_store()
    return len(user_warnings)


def _get_warnings(guild_id: int, user_id: int) -> List[dict[str, Any]]:
    return _WARNINGS.get(str(guild_id), {}).get(str(user_id), [])


def _contains_forbidden_text(message: str) -> tuple[bool, str | None]:
    lowered = message.lower()
    collapsed = re.sub(r"[^a-z0-9]+", "", lowered)
    for word in FORBIDDEN_WORDS:
        if word in lowered or word in collapsed:
            return True, word
    return False, None


def _clamp_field(value: str, limit: int = 900) -> str:
    value = value.strip()
    if len(value) <= limit:
        return value or "N/A"
    return value[: limit - 3] + "..."


_DURATION_PATTERN = re.compile(r"(\d+)([smhd])")
_MAX_TIMEOUT = timedelta(days=28)


def _parse_duration(duration: str) -> timedelta:
    matches = _DURATION_PATTERN.findall(duration.lower())
    if not matches:
        raise ValueError(
            "Invalid duration. Use formats like 30m, 2h, or 1h30m (s/m/h/d)."
        )
    total = timedelta()
    for amount, unit in matches:
        value = int(amount)
        if unit == "s":
            total += timedelta(seconds=value)
        elif unit == "m":
            total += timedelta(minutes=value)
        elif unit == "h":
            total += timedelta(hours=value)
        elif unit == "d":
            total += timedelta(days=value)
    if total <= timedelta(seconds=0) or total > _MAX_TIMEOUT:
        raise ValueError("Duration must be between 1 second and 28 days.")
    return total


def _assert_actionable(actor: discord.Member, target: discord.Member) -> None:
    if actor == target:
        raise app_commands.AppCommandError("You cannot target yourself.")
    if target == target.guild.owner:
        raise app_commands.AppCommandError("You cannot target the server owner.")
    if actor != actor.guild.owner and target.top_role >= actor.top_role:
        raise app_commands.AppCommandError(
            "You cannot target someone with an equal or higher role."
        )


def _require_config() -> BotConfig:
    if _config is None:
        raise RuntimeError(
            "Bot configuration not loaded. Did you run bot.py as a script?"
        )
    return _config


TicketType = Literal["support", "application"]


@dataclass(frozen=True)
class BotConfig:
    token: str
    guild_id: int
    role_id: int
    welcome_channel_id: int | None = None
    support_channel_id: int | None = None
    support_team_role_id: int | None = None
    application_channel_id: int | None = None
    application_team_role_id: int | None = None

    @classmethod
    def from_env(cls) -> "BotConfig":
        token = os.environ.get("DISCORD_TOKEN", "").strip()
        if not token or token.lower().startswith("replace-with"):
            raise RuntimeError(
                "DISCORD_TOKEN env var is required. Set it in .env or your process manager."
            )

        def _coerce_int(name: str, *, default: int | None, required: bool) -> int | None:
            value = os.environ.get(name)
            if value is None or value.strip() == "":
                value = str(default) if default is not None else None
            if value is None:
                if required:
                    raise RuntimeError(f"{name} is required.")
                return None
            try:
                return int(value)
            except ValueError as exc:
                raise RuntimeError(f"{name} must be an integer.") from exc

        guild_id = _coerce_int(
            "DISCORD_GUILD_ID", default=DEFAULT_CONFIG["guild_id"], required=True
        )
        role_id = _coerce_int(
            "DISCORD_ROLE_ID", default=DEFAULT_CONFIG["role_id"], required=True
        )
        welcome_channel_id = _coerce_int(
            "DISCORD_WELCOME_CHANNEL_ID",
            default=DEFAULT_CONFIG["welcome_channel_id"],
            required=False,
        )
        support_channel_id = _coerce_int(
            "DISCORD_SUPPORT_CHANNEL_ID",
            default=DEFAULT_CONFIG.get("support_channel_id"),
            required=False,
        )
        support_team_role_id = _coerce_int(
            "DISCORD_SUPPORT_TEAM_ROLE_ID",
            default=DEFAULT_CONFIG.get("support_team_role_id"),
            required=False,
        )
        application_channel_id = _coerce_int(
            "DISCORD_APPLICATION_CHANNEL_ID",
            default=DEFAULT_CONFIG.get("application_channel_id"),
            required=False,
        )
        application_team_role_id = _coerce_int(
            "DISCORD_APPLICATION_TEAM_ROLE_ID",
            default=DEFAULT_CONFIG.get("application_team_role_id"),
            required=False,
        )
        return cls(
            token=token,
            guild_id=guild_id or 0,
            role_id=role_id or 0,
            welcome_channel_id=welcome_channel_id,
            support_channel_id=support_channel_id,
            support_team_role_id=support_team_role_id,
            application_channel_id=application_channel_id,
            application_team_role_id=application_team_role_id,
        )


intents = discord.Intents.default()
intents.members = True
intents.guilds = True
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)


async def _resolve_role(guild: discord.Guild) -> discord.Role:
    """Fetch the autorole for the guild, raising if it cannot be found."""
    config = _require_config()
    if guild.id != config.guild_id:
        raise RuntimeError("Bot is configured for a different guild.")

    role = guild.get_role(config.role_id)
    if role is None:
        try:
            role = await guild.fetch_role(config.role_id)
        except discord.HTTPException as exc:
            raise RuntimeError(
                f"Unable to fetch role {config.role_id} in guild {guild.id}."
            ) from exc
    if role is None:
        raise RuntimeError(
            f"Role id {config.role_id} is not available in guild {guild.id}."
        )
    return role


async def _resolve_welcome_channel(
    guild: discord.Guild,
) -> discord.TextChannel | None:
    """Resolve the welcome channel with fallbacks."""
    config = _require_config()
    me = guild.me
    permissions_for = (
        (lambda channel: channel.permissions_for(me) if me else None)
    )

    async def _ensure_text_channel(
        channel: discord.abc.GuildChannel | None,
    ) -> discord.TextChannel | None:
        if isinstance(channel, discord.TextChannel):
            perms = permissions_for(channel)
            if perms and perms.send_messages:
                return channel
        return None

    candidate: discord.TextChannel | None = None
    target_channel_id = config.welcome_channel_id or DEFAULT_CONFIG["welcome_channel_id"]
    if target_channel_id:
        channel = guild.get_channel(target_channel_id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(target_channel_id)
            except discord.HTTPException as exc:
                LOGGER.error(
                    "Failed to fetch welcome channel %s: %s",
                    target_channel_id,
                    exc,
                )
        candidate = await _ensure_text_channel(channel)
        if candidate:
            return candidate

    candidate = await _ensure_text_channel(guild.system_channel)
    if candidate:
        return candidate

    for text_channel in guild.text_channels:
        perms = permissions_for(text_channel)
        if perms and perms.send_messages:
            return text_channel
    return None


SELF_ROLES_FILE = DATA_DIR / "self_roles.json"


def _load_self_role_configs() -> list[dict[str, Any]]:
    DATA_DIR.mkdir(exist_ok=True)
    if SELF_ROLES_FILE.exists():
        try:
            with SELF_ROLES_FILE.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
                if isinstance(data, list):
                    return data  # type: ignore[return-value]
        except json.JSONDecodeError as exc:
            LOGGER.warning("Failed to parse self-role file: %s", exc)
    return []


def _save_self_role_configs() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    with SELF_ROLES_FILE.open("w", encoding="utf-8") as handle:
        json.dump(_SELF_ROLE_CONFIGS, handle, indent=2)


_SELF_ROLE_CONFIGS: list[dict[str, Any]] = _load_self_role_configs()


class SelfRoleButton(discord.ui.Button):
    def __init__(self, role_id: int, label: str) -> None:
        super().__init__(
            label=label[:80] or "Role",
            style=discord.ButtonStyle.secondary,
            custom_id=f"selfrole:{role_id}",
        )
        self.role_id = role_id

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "This action can only be used inside the server.",
                ephemeral=True,
            )
            return

        role = interaction.guild.get_role(self.role_id)
        if role is None:
            await interaction.response.send_message(
                "That role no longer exists. Please ask an admin to refresh the panel.",
                ephemeral=True,
            )
            return

        try:
            if role in interaction.user.roles:
                await interaction.user.remove_roles(role, reason="Self-role panel toggle")
                message = f"Removed {role.mention}."
            else:
                await interaction.user.add_roles(role, reason="Self-role panel toggle")
                message = f"Added {role.mention}."
        except discord.HTTPException:
            await interaction.response.send_message(
                "I could not update your roles. Please ensure I have permission.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(message, ephemeral=True)


class SelfRoleView(discord.ui.View):
    def __init__(self, role_ids: list[int], guild: discord.Guild | None = None) -> None:
        super().__init__(timeout=None)
        for role_id in role_ids:
            label = "Role"
            if guild:
                role = guild.get_role(role_id)
                if role:
                    label = role.name
            self.add_item(SelfRoleButton(role_id, label))


def _register_self_role_view(entry: dict[str, Any]) -> None:
    guild = bot.get_guild(entry.get("guild_id", 0))
    role_ids = [int(role_id) for role_id in entry.get("roles", [])]
    view = SelfRoleView(role_ids, guild)
    bot.add_view(view, message_id=entry.get("message_id"))


def _build_self_role_embed(roles: list[discord.Role]) -> discord.Embed:
    lines = [role.mention for role in roles]
    embed = discord.Embed(
        title="Choose Your Roles",
        description="Tap a button below to toggle the matching role.",
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="Available roles",
        value="\n".join(lines),
        inline=False,
    )
    embed.set_footer(text=f"{BRAND_NAME} • Self roles")
    return embed


class TicketPanelButton(discord.ui.Button):
    _LABELS: dict[TicketType, str] = {
        "support": "Open Support Ticket",
        "application": "Submit Application",
    }
    _EMOJIS: dict[TicketType, str] = {"support": "🎫", "application": "📝"}

    def __init__(self, ticket_type: TicketType) -> None:
        label = self._LABELS[ticket_type]
        emoji = self._EMOJIS[ticket_type]
        style = (
            discord.ButtonStyle.primary
            if ticket_type == "support"
            else discord.ButtonStyle.success
        )
        super().__init__(
            label=label,
            emoji=emoji,
            style=style,
            custom_id=f"ticket:{ticket_type}",
        )
        self.ticket_type = ticket_type

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        config = await _guard_interaction_in_guild(interaction)
        if config is None or interaction.guild is None:
            return
        if not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "Join the server to open a support ticket.",
                ephemeral=True,
            )
            return
        await _open_ticket(
            interaction, interaction.user, config, ticket_type=self.ticket_type
        )


class TicketPanelView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(TicketPanelButton("support"))


class ApplicationSelect(discord.ui.Select):
    def __init__(self) -> None:
        options = [
            discord.SelectOption(
                label=label,
                value=key,
                description=description[:90],
                emoji="📝",
            )
            for key, label, description in APPLICATION_TYPES
        ]
        super().__init__(
            placeholder="Velg hvilken søknad du vil sende …",
            min_values=1,
            max_values=1,
            custom_id="application:select",
            options=options,
        )

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        config = await _guard_interaction_in_guild(interaction)
        if config is None or interaction.guild is None:
            return
        if not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "Join the server to submit an application.",
                ephemeral=True,
            )
            return
        selection = self.values[0]
        data = APPLICATION_TYPE_LOOKUP.get(selection)
        if data is None:
            await interaction.response.send_message(
                "That application type is not available.",
                ephemeral=True,
            )
            return
        modal = ApplicationModal(
            member=interaction.user,
            guild=interaction.guild,
            config=config,
            application_key=selection,
            application_label=data["label"],
        )
        await interaction.response.send_modal(modal)


class ApplicationPanelView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(ApplicationSelect())


class ApplicationModal(discord.ui.Modal):
    def __init__(
        self,
        *,
        member: discord.Member,
        guild: discord.Guild,
        config: BotConfig,
        application_key: str,
        application_label: str,
    ) -> None:
        self.member = member
        self.guild = guild
        self.config = config
        self.application_key = application_key
        self.application_label = application_label
        super().__init__(title=f"{application_label} Application")
        self.discord_user_input = discord.ui.TextInput(
            label="Discord username",
            placeholder="imcloudiie",
            default=str(member),
            max_length=120,
        )
        self.age_input = discord.ui.TextInput(
            label="Age (16+)",
            placeholder="18",
            max_length=3,
        )
        self.experience_input = discord.ui.TextInput(
            label="Relevant experience (servers, skills, etc.)",
            style=discord.TextStyle.paragraph,
            max_length=500,
        )
        self.motivation_input = discord.ui.TextInput(
            label=f"Why do you want to join as {application_label}?",
            style=discord.TextStyle.paragraph,
            max_length=600,
        )
        self.add_item(self.discord_user_input)
        self.add_item(self.age_input)
        self.add_item(self.experience_input)
        self.add_item(self.motivation_input)
        if application_key == "developer":
            self.developer_input = discord.ui.TextInput(
                label="Developer challenge response",
                style=discord.TextStyle.paragraph,
                max_length=1000,
                placeholder=(
                    "Explain how you'd optimize a start.bat for a Spigot/JAR server, "
                    "outline a Discord bot stack (backend/frontend/API), describe a "
                    "BungeeCord plugin that stores data in MariaDB, and list the SQL "
                    "commands needed to set up the database/user/table."
                ),
            )
            self.add_item(self.developer_input)
        else:
            self.developer_input = None

    async def on_submit(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        if interaction.guild != self.guild:
            await interaction.response.send_message(
                "This server is no longer available.",
                ephemeral=True,
            )
            return
        try:
            age_value = int(self.age_input.value.strip())
        except ValueError:
            await interaction.response.send_message(
                "Please enter your age as a number (16+).",
                ephemeral=True,
            )
            return
        if age_value < 16:
            await interaction.response.send_message(
                "You must be at least 16 to apply.",
                ephemeral=True,
            )
            return
        thread, error = await _create_ticket_thread(
            self.guild,
            self.member,
            ticket_type="application",
        )
        if thread is None:
            await interaction.response.send_message(error or "Could not create ticket.", ephemeral=True)
            return
        embed = discord.Embed(
            title=f"{self.application_label} application",
            color=discord.Color.blurple(),
            description=(
                f"{self.member.mention} submitted a {self.application_label} application."
            ),
        )
        embed.add_field(
            name="Discord username",
            value=_clamp_field(self.discord_user_input.value),
            inline=True,
        )
        embed.add_field(name="Age", value=str(age_value), inline=True)
        embed.add_field(
            name="Experience",
            value=_clamp_field(self.experience_input.value),
            inline=False,
        )
        embed.add_field(
            name="Motivation",
            value=_clamp_field(self.motivation_input.value),
            inline=False,
        )
        if self.developer_input is not None:
            embed.add_field(
                name="Developer challenge",
                value=_clamp_field(self.developer_input.value, limit=1000),
                inline=False,
            )
        embed.set_footer(text=f"{BRAND_NAME} • Applications")
        ticket_role = _get_ticket_role(self.guild, self.config, "application")
        ping_parts = [self.member.mention]
        if ticket_role:
            ping_parts.append(ticket_role.mention)
        content = " ".join(ping_parts).strip()
        try:
            await thread.send(content=content, embed=embed)
        except discord.HTTPException as exc:
            LOGGER.warning("Failed to post application for %s: %s", self.member, exc)
        entry = _get_ticket_entry_by_thread(self.guild.id, thread.id)
        if entry is not None:
            entry["application_type"] = self.application_key
            entry["application_label"] = self.application_label
            _save_ticket_state()
        await interaction.response.send_message(
            f"Application submitted! Continue the review in {thread.mention}.",
            ephemeral=True,
        )


def _get_ticket_role(
    guild: discord.Guild, config: BotConfig, ticket_type: TicketType
) -> discord.Role | None:
    panel_state = _ticket_panel_store(guild.id)
    role_id: int | None
    if ticket_type == "support":
        role_id = config.support_team_role_id or _coerce_int_id(
            panel_state.get("support_role_id")
        )
    else:
        role_id = config.application_team_role_id or _coerce_int_id(
            panel_state.get("application_role_id")
        )
    if not role_id:
        return None
    return guild.get_role(role_id)


def _build_ticket_panel_embed(
    guild: discord.Guild,
    support_role: discord.Role | None,
) -> discord.Embed:
    role_line = (
        f"{support_role.mention} and the staff team"
        if support_role
        else "Our support team"
    )
    description = (
        "Need help or want to talk to staff? Tap one of the buttons below to start a "
        "private thread where only you and the moderators can see the conversation."
    )
    embed = discord.Embed(
        title="PvPHeroes Support Desk",
        description=description,
        color=discord.Color.green(),
    )
    embed.add_field(
        name="Need live help?",
        value=(
            f"Tap **Open Support Ticket** for moderation issues, reports, or quick help. "
            f"{role_line} will be pinged immediately."
        ),
        inline=False,
    )
    embed.add_field(
        name="Tips",
        value="Include proof/screenshots where relevant so we can resolve things faster.",
        inline=False,
    )
    embed.set_footer(text=f"{BRAND_NAME} • Support desk")
    return embed


def _build_application_panel_embed(
    guild: discord.Guild,
) -> discord.Embed:
    embed = discord.Embed(
        title="Apply Here",
        description=(
            "Pick the team you want to apply for using the dropdown below. "
            "You'll be asked a few quick questions before the staff team reviews your application."
        ),
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="Available applications",
        value="\n".join(f"• **{label}** — {description}" for _, label, description in APPLICATION_TYPES),
        inline=False,
    )
    embed.add_field(
        name="Heads up",
        value="You must be 16+ and able to answer the experience questions honestly.",
        inline=False,
    )
    embed.set_footer(text=f"{BRAND_NAME} • Applications")
    return embed


def _format_ticket_thread_name(member: discord.Member) -> str:
    base = re.sub(r"[^a-z0-9-]+", "-", member.name.lower())
    base = base.strip("-") or "ticket"
    name = f"{base}-{member.id}"
    return name[:90]


async def _resolve_ticket_parent_channel(
    guild: discord.Guild, ticket_type: TicketType
) -> discord.TextChannel | None:
    config = _require_config()
    panel_state = _ticket_panel_store(guild.id)
    candidate_ids: list[int | None] = []
    if ticket_type == "support":
        candidate_ids.extend(
            (
                config.support_channel_id,
                _coerce_int_id(panel_state.get("support_channel_id")),
                _coerce_int_id(panel_state.get("panel_channel_id")),
                _coerce_int_id(DEFAULT_CONFIG.get("support_channel_id")),
            )
        )
    else:
        candidate_ids.extend(
            (
                config.application_channel_id,
                _coerce_int_id(panel_state.get("application_channel_id")),
            )
        )
    return await _resolve_text_channel_candidates(
        guild, candidate_ids, require_threads=True, log_label=f"{ticket_type} ticket"
    )


async def _resolve_text_channel_candidates(
    guild: discord.Guild,
    candidates: Sequence[int | None],
    *,
    require_threads: bool,
    log_label: str,
) -> discord.TextChannel | None:
    seen: set[int] = set()
    for candidate in candidates:
        channel_id = _coerce_int_id(candidate)
        if not channel_id or channel_id in seen:
            continue
        seen.add(channel_id)
        channel = guild.get_channel(channel_id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(channel_id)
            except discord.HTTPException as exc:
                LOGGER.error("Failed to fetch %s channel %s: %s", log_label, channel_id, exc)
                continue
        if not isinstance(channel, discord.TextChannel):
            LOGGER.error("%s channel %s is not a text channel.", log_label.capitalize(), channel)
            continue
        if not _channel_has_ticket_perms(channel, require_threads=require_threads):
            continue
        return channel
    return None


def _channel_has_ticket_perms(
    channel: discord.TextChannel, *, require_threads: bool
) -> bool:
    me = channel.guild.me
    perms = channel.permissions_for(me) if me else None
    if not perms or not perms.send_messages:
        LOGGER.error("Missing permission to send messages in %s", channel)
        return False
    if require_threads and not perms.create_private_threads:
        LOGGER.error("Missing create_private_threads permission in %s", channel)
        return False
    return True


async def _fetch_ticket_thread(
    guild: discord.Guild, thread_id: int
) -> discord.Thread | None:
    thread = guild.get_thread(thread_id)
    if thread:
        return thread
    try:
        channel = await guild.fetch_channel(thread_id)
    except discord.HTTPException:
        return None
    if isinstance(channel, discord.Thread):
        return channel
    return None


async def _ensure_support_panel(
    guild: discord.Guild, *, force_refresh: bool = False
) -> discord.Message | None:
    config = _require_config()
    channel = await _resolve_ticket_parent_channel(guild, "support")
    if channel is None:
        LOGGER.error("Cannot ensure support panel without a support channel.")
        return None
    panel_state = _ticket_panel_store(guild.id)
    panel_state["panel_channel_id"] = channel.id
    message_id = panel_state.get("message_id")
    view = TicketPanelView()
    if force_refresh and message_id:
        try:
            stale = await channel.fetch_message(message_id)
            await stale.delete()
        except discord.HTTPException:
            pass
        message_id = None
    if message_id:
        bot.add_view(view, message_id=message_id)
        try:
            return await channel.fetch_message(message_id)
        except (discord.NotFound, discord.HTTPException):
            LOGGER.warning(
                "Stored support panel %s missing in %s, recreating.",
                message_id,
                channel,
            )
            message_id = None
    embed = _build_ticket_panel_embed(
        guild,
        _get_ticket_role(guild, config, "support"),
    )
    message = await channel.send(embed=embed, view=view)
    bot.add_view(view, message_id=message.id)
    panel_state["channel_id"] = channel.id
    panel_state["message_id"] = message.id
    _save_ticket_state()
    LOGGER.info(
        "Support ticket panel posted in %s (%s)",
        channel,
        channel.id,
    )
    return message


async def _ensure_application_panel(
    guild: discord.Guild, *, force_refresh: bool = False
) -> discord.Message | None:
    config = _require_config()
    panel_state = _ticket_panel_store(guild.id)
    application_channel_id = (
        config.application_channel_id
        or _coerce_int_id(panel_state.get("application_channel_id"))
    )
    if not application_channel_id:
        return None
    channel = guild.get_channel(application_channel_id)
    if channel is None:
        try:
            channel = await guild.fetch_channel(application_channel_id)
        except discord.HTTPException as exc:
            LOGGER.error("Failed to fetch application channel %s: %s", application_channel_id, exc)
            return None
    if not isinstance(channel, discord.TextChannel):
        LOGGER.error("Application channel %s is not a text channel.", application_channel_id)
        return None
    if not _channel_has_ticket_perms(channel, require_threads=True):
        return None
    message_id = panel_state.get("application_message_id")
    view = ApplicationPanelView()
    if force_refresh and message_id:
        try:
            stale = await channel.fetch_message(message_id)
            await stale.delete()
        except discord.HTTPException:
            pass
        message_id = None
    if message_id:
        bot.add_view(view, message_id=message_id)
        try:
            return await channel.fetch_message(message_id)
        except (discord.NotFound, discord.HTTPException):
            LOGGER.warning(
                "Stored application panel %s missing in %s, recreating.",
                message_id,
                channel,
            )
            message_id = None
    embed = _build_application_panel_embed(guild)
    message = await channel.send(embed=embed, view=view)
    bot.add_view(view, message_id=message.id)
    panel_state["application_message_id"] = message.id
    panel_state["application_channel_id"] = channel.id
    _save_ticket_state()
    LOGGER.info(
        "Application panel posted in %s (%s)",
        channel,
        channel.id,
    )
    return message


def _ticket_type_display(ticket_type: TicketType) -> str:
    return "support ticket" if ticket_type == "support" else "application ticket"


def _ticket_type_title(ticket_type: TicketType) -> str:
    return "Support ticket opened" if ticket_type == "support" else "Application received"


async def _open_ticket(
    interaction: discord.Interaction,
    member: discord.Member,
    config: BotConfig,
    *,
    ticket_type: TicketType,
) -> None:
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message(
            "This action must be used inside the guild.",
            ephemeral=True,
        )
        return
    thread, error_message = await _create_ticket_thread(
        guild,
        member,
        ticket_type=ticket_type,
    )
    if thread is None:
        await interaction.response.send_message(
            error_message or "I could not create that ticket.",
            ephemeral=True,
        )
        return
    ticket_role = _get_ticket_role(guild, config, ticket_type)
    embed = discord.Embed(
        title=_ticket_type_title(ticket_type),
        description=(
            "Thanks for reaching out! Share the details below and a staff member will reply."
        ),
        color=discord.Color.green() if ticket_type == "support" else discord.Color.blurple(),
    )
    embed.add_field(name="Opened by", value=member.mention, inline=True)
    embed.add_field(
        name="Ticket type",
        value=_ticket_type_display(ticket_type).title(),
        inline=True,
    )
    embed.set_footer(text=f"{BRAND_NAME} • Support desk")
    ping_parts = [member.mention]
    if ticket_role:
        ping_parts.append(ticket_role.mention)
    content = " ".join(ping_parts)
    try:
        await thread.send(content=content.strip(), embed=embed)
    except discord.HTTPException as exc:
        LOGGER.warning("Failed to send intro message for ticket %s: %s", thread.id, exc)
    await interaction.response.send_message(
        f"Ticket created: {thread.mention}",
        ephemeral=True,
    )


def _is_support_agent(member: discord.Member, config: BotConfig) -> bool:
    for ticket_type in ("support", "application"):
        role = _get_ticket_role(member.guild, config, ticket_type)
        if role and role in member.roles:
            return True
    perms = member.guild_permissions
    return bool(
        perms.manage_threads
        or perms.manage_guild
        or perms.administrator
        or perms.manage_channels
    )


async def _close_ticket_thread(
    thread: discord.Thread,
    *,
    actor: discord.Member,
    reason: str | None = None,
) -> bool:
    entry = _get_ticket_entry_by_thread(thread.guild.id, thread.id)
    if not entry or entry.get("status") != "open":
        return False
    if thread.archived:
        try:
            await thread.edit(archived=False)
        except discord.HTTPException as exc:
            LOGGER.warning("Failed to unarchive ticket %s: %s", thread.id, exc)
    summary = f"Ticket closed by {actor.mention}"
    if reason:
        summary += f": {reason}"
    try:
        await thread.send(summary)
    except discord.HTTPException as exc:
        LOGGER.warning("Failed to send closure message in %s: %s", thread.id, exc)
    reason_text = reason or "Support ticket closed"
    try:
        await thread.edit(archived=True, locked=True, reason=reason_text)
    except discord.HTTPException as exc:
        LOGGER.warning("Failed to lock ticket %s: %s", thread.id, exc)
    _record_ticket_closed(thread.guild.id, thread.id, closed_by=actor.id, reason=reason)
    return True


async def _ensure_category_channel(
    guild: discord.Guild, name: str, *, reason: str
) -> tuple[discord.CategoryChannel, bool]:
    category = discord.utils.get(guild.categories, name=name)
    if category:
        return category, False
    category = await guild.create_category(name, reason=reason)
    return category, True


async def _ensure_text_channel_within(
    guild: discord.Guild,
    *,
    name: str,
    category: discord.CategoryChannel | None,
    reason: str,
    topic: str | None = None,
    slowmode: int | None = None,
    overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] | None = None,
) -> tuple[discord.TextChannel, bool]:
    existing: discord.TextChannel | None = None
    if category:
        existing = discord.utils.get(category.text_channels, name=name)
    if existing is None:
        existing = discord.utils.get(guild.text_channels, name=name)
    if existing:
        return existing, False
    channel = await guild.create_text_channel(
        name,
        category=category,
        topic=topic,
        overwrites=overwrites,
        slowmode_delay=slowmode or 0,
        reason=reason,
    )
    return channel, True


async def _setup_ticket_channels(guild: discord.Guild) -> str:
    reason = "Setup command: ticket infrastructure"
    category, cat_created = await _ensure_category_channel(
        guild, TICKET_CATEGORY_NAME, reason=reason
    )
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            send_messages=True,
            view_channel=True,
            create_private_threads=True,
        )
    }
    channel, chan_created = await _ensure_text_channel_within(
        guild,
        name=TICKET_CHANNEL_NAME,
        category=category,
        reason=reason,
        topic=f"Support desk for {BRAND_NAME}.",
        overwrites=overwrites,
    )
    panel_state = _ticket_panel_store(guild.id)
    panel_state["support_channel_id"] = channel.id
    panel_state.setdefault("panel_channel_id", channel.id)
    _save_ticket_state()
    summary = []
    if cat_created:
        summary.append(f"category {category.name}")
    if chan_created:
        summary.append(channel.mention)
    if not summary:
        summary.append("already configured")
    return f"Ticket hub: {', '.join(summary)}"


async def _setup_application_channels(guild: discord.Guild) -> str:
    reason = "Setup command: application hub"
    category, cat_created = await _ensure_category_channel(
        guild, APPLICATION_CATEGORY_NAME, reason=reason
    )
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            send_messages=True,
            view_channel=True,
            create_private_threads=True,
        )
    }
    channel, chan_created = await _ensure_text_channel_within(
        guild,
        name=APPLICATION_CHANNEL_NAME,
        category=category,
        reason=reason,
        topic="Submit staff or partner applications here.",
        overwrites=overwrites,
    )
    panel_state = _ticket_panel_store(guild.id)
    panel_state["application_channel_id"] = channel.id
    _save_ticket_state()
    summary = []
    if cat_created:
        summary.append(f"category {category.name}")
    if chan_created:
        summary.append(channel.mention)
    if not summary:
        summary.append("already configured")
    return f"Applications: {', '.join(summary)}"


async def _setup_support_roles(guild: discord.Guild) -> str:
    reason = "Setup command: support roles"
    support_role = discord.utils.get(guild.roles, name="Support Team")
    if support_role is None:
        support_role = await guild.create_role(
            name="Support Team",
            mentionable=True,
            colour=discord.Color.blurple(),
            reason=reason,
        )
    application_role = discord.utils.get(guild.roles, name="Application Review")
    if application_role is None:
        application_role = await guild.create_role(
            name="Application Review",
            mentionable=True,
            colour=discord.Color.gold(),
            reason=reason,
        )
    panel_state = _ticket_panel_store(guild.id)
    panel_state["support_role_id"] = support_role.id
    panel_state["application_role_id"] = application_role.id
    _save_ticket_state()
    return (
        f"Roles ready: {support_role.mention} + {application_role.mention}"
    )


async def _setup_important_category(guild: discord.Guild) -> str:
    reason = "Setup command: important category"
    category, cat_created = await _ensure_category_channel(
        guild, IMPORTANT_CATEGORY_NAME, reason=reason
    )
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            send_messages=False, view_channel=True
        )
    }
    channel, chan_created = await _ensure_text_channel_within(
        guild,
        name=IMPORTANT_CHANNEL_NAME,
        category=category,
        reason=reason,
        topic="Key information and rules for everyone.",
        overwrites=overwrites,
    )
    summary = []
    if cat_created:
        summary.append(f"category {category.name}")
    if chan_created:
        summary.append(channel.mention)
    if not summary:
        summary.append("already configured")
    return f"Important hub: {', '.join(summary)}"


async def _setup_channel_bundle(guild: discord.Guild) -> str:
    reason = "Setup command: community channels"
    category, cat_created = await _ensure_category_channel(
        guild, COMMUNITY_CATEGORY_NAME, reason=reason
    )
    created_channels: list[str] = []
    for name, topic in COMMUNITY_CHANNEL_BLUEPRINT:
        channel, created = await _ensure_text_channel_within(
            guild,
            name=name,
            category=category,
            reason=reason,
            topic=topic,
        )
        if created:
            created_channels.append(channel.mention)
    summary_parts = []
    if cat_created:
        summary_parts.append(f"category {category.name}")
    if created_channels:
        summary_parts.extend(created_channels)
    if not summary_parts:
        summary_parts.append("already configured")
    return f"Community bundle: {', '.join(summary_parts)}"


def _format_ordinal(value: int) -> str:
    if 10 <= value % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")
    return f"{value}{suffix}"


async def _send_welcome_message(member: discord.Member) -> None:
    channel = await _resolve_welcome_channel(member.guild)
    if channel is None:
        LOGGER.warning(
            "No suitable welcome channel found in guild %s", member.guild.id
        )
        return

    member_count = member.guild.member_count or len(member.guild.members)
    ordinal = _format_ordinal(member_count)
    embed = discord.Embed(
        title=f"Welcome to {BRAND_NAME}!",
        description=(
            f"{member.mention}, welcome to **{BRAND_NAME}**!\n"
            f"You are the {ordinal} member in this community (#{member_count:,})."
        ),
        color=discord.Color.blurple(),
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(
        name="Getting started",
        value="Check out the info channels and say hi to everyone!",
        inline=False,
    )
    embed.set_footer(text=BRAND_NAME)

    try:
        await channel.send(embed=embed)
        LOGGER.info("Welcome message sent for %s in %s", member, channel)
    except discord.HTTPException as exc:
        LOGGER.error("Failed to send welcome message for %s: %s", member, exc)


async def _guard_interaction_in_guild(
    interaction: discord.Interaction,
) -> BotConfig | None:
    config = _require_config()
    if interaction.guild is None or interaction.guild.id != config.guild_id:
        message = "This command can only be used inside the configured guild."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
        return None
    return config


async def _guard_interaction_moderator(
    interaction: discord.Interaction,
) -> tuple[BotConfig, discord.Member] | None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None:
        return None
    if not isinstance(interaction.user, discord.Member):
        message = "This command can only be used inside the guild."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
        return None
    return config, interaction.user


@bot.event
async def on_message(message: discord.Message) -> None:
    if message.author.bot:
        return

    try:
        config = _require_config()
    except RuntimeError:
        await bot.process_commands(message)
        return

    if message.guild is None or message.guild.id != config.guild_id:
        await bot.process_commands(message)
        return

    flagged, banned_word = _contains_forbidden_text(message.content)
    if flagged:
        reason = (
            f"Automod caught prohibited term '{banned_word}'" if banned_word else ""
        )
        try:
            await message.delete()
        except discord.HTTPException:
            LOGGER.warning("Failed to delete flagged message from %s", message.author)
        count = _record_warning(
            guild_id=message.guild.id,
            user_id=message.author.id,
            moderator_id=bot.user.id if bot.user else 0,
            reason=reason or "Automated language filter",
        )
        try:
            await message.channel.send(
                f"{message.author.mention} {FORBIDDEN_MESSAGE} "
                f"(warning #{count}).",
                delete_after=15,
            )
        except discord.HTTPException:
            LOGGER.warning("Failed to send automod notice in %s", message.channel.id)

    await bot.process_commands(message)


@bot.event
async def on_ready() -> None:
    config = _require_config()
    guild = bot.get_guild(config.guild_id)
    guild_info = f" guild={guild.name} ({guild.id})" if guild else ""
    LOGGER.info("Bot connected as %s.%s", bot.user, guild_info)
    global _TREE_SYNCED, _SELF_ROLE_VIEWS_REGISTERED
    if not _SELF_ROLE_VIEWS_REGISTERED:
        for entry in _SELF_ROLE_CONFIGS:
            _register_self_role_view(entry)
        _SELF_ROLE_VIEWS_REGISTERED = True
    if not _TREE_SYNCED:
        try:
            await bot.tree.sync(guild=discord.Object(id=config.guild_id))
            _TREE_SYNCED = True
            LOGGER.info("Slash commands synced for guild %s", config.guild_id)
        except discord.HTTPException as exc:
            LOGGER.error("Failed to sync slash commands: %s", exc)
    if guild:
        try:
            await _ensure_support_panel(guild)
        except discord.HTTPException as exc:
            LOGGER.error("Failed to ensure support panel: %s", exc)
        try:
            await _ensure_application_panel(guild)
        except discord.HTTPException as exc:
            LOGGER.error("Failed to ensure application panel: %s", exc)


@bot.event
async def on_member_join(member: discord.Member) -> None:
    config = _require_config()
    if member.guild.id != config.guild_id:
        return

    try:
        role = await _resolve_role(member.guild)
    except RuntimeError as exc:
        LOGGER.error("Autorole resolution failed: %s", exc)
        return

    if role in member.roles:
        LOGGER.debug("%s already has autorole", member)
        return

    try:
        await member.add_roles(role, reason="Auto role assignment")
        LOGGER.info("Assigned autorole to %s", member)
    except discord.HTTPException as exc:
        LOGGER.error("Failed to assign role to %s: %s", member, exc)
    finally:
        await _send_welcome_message(member)


@bot.tree.command(
    name="autorole_refresh",
    description="Force reapply the configured autorole to every member.",
)
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.checks.has_permissions(manage_roles=True)
async def autorole_refresh_slash(interaction: discord.Interaction) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None:
        return

    await interaction.response.defer(thinking=True, ephemeral=True)
    try:
        role = await _resolve_role(interaction.guild)
    except RuntimeError as exc:
        await interaction.followup.send(
            f"Autorole is not configured correctly: {exc}", ephemeral=True
        )
        return

    updated = 0
    for member in interaction.guild.members:
        if role not in member.roles:
            try:
                await member.add_roles(role, reason="Autorole refresh command")
            except discord.HTTPException as exc:  # Continue updating others
                LOGGER.error("Failed to add role to %s: %s", member, exc)
                continue
            updated += 1

    await interaction.followup.send(
        f"Autorole applied to {updated} member(s).", ephemeral=True
    )


@bot.tree.command(name="ban", description="Ban a member from the server.")
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(member="Member to ban", reason="Reason for the ban")
@app_commands.checks.has_permissions(ban_members=True)
@app_commands.checks.bot_has_permissions(ban_members=True)
async def slash_ban(
    interaction: discord.Interaction,
    member: discord.Member,
    reason: str | None = None,
) -> None:
    guarded = await _guard_interaction_moderator(interaction)
    if guarded is None:
        return
    _, actor = guarded
    reason_text = reason or "No reason provided."
    _assert_actionable(actor, member)
    await member.ban(reason=f"{actor} - {reason_text}", delete_message_days=0)
    await interaction.response.send_message(
        f"{member.mention} has been banned. Reason: {reason_text}",
        ephemeral=False,
    )


@bot.tree.command(name="kick", description="Kick a member from the server.")
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(member="Member to kick", reason="Reason for the kick")
@app_commands.checks.has_permissions(kick_members=True)
@app_commands.checks.bot_has_permissions(kick_members=True)
async def slash_kick(
    interaction: discord.Interaction,
    member: discord.Member,
    reason: str | None = None,
) -> None:
    guarded = await _guard_interaction_moderator(interaction)
    if guarded is None:
        return
    _, actor = guarded
    reason_text = reason or "No reason provided."
    _assert_actionable(actor, member)
    await member.kick(reason=f"{actor} - {reason_text}")
    await interaction.response.send_message(
        f"{member.mention} has been kicked. Reason: {reason_text}", ephemeral=False
    )


@bot.tree.command(
    name="mute",
    description="Timeout a member. Duration supports s/m/h/d (e.g. 30m).",
)
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(
    member="Member to mute",
    duration="Examples: 30m, 2h, 1h30m",
    reason="Reason for the mute",
)
@app_commands.checks.has_permissions(moderate_members=True)
@app_commands.checks.bot_has_permissions(moderate_members=True)
async def slash_mute(
    interaction: discord.Interaction,
    member: discord.Member,
    duration: str,
    reason: str | None = None,
) -> None:
    guarded = await _guard_interaction_moderator(interaction)
    if guarded is None:
        return
    _, actor = guarded
    _assert_actionable(actor, member)
    try:
        delta = _parse_duration(duration)
    except ValueError as exc:
        if interaction.response.is_done():
            await interaction.followup.send(str(exc), ephemeral=True)
        else:
            await interaction.response.send_message(str(exc), ephemeral=True)
        return
    until = discord.utils.utcnow() + delta
    reason_text = reason or "No reason provided."
    await member.timeout(until, reason=f"{actor} - {reason_text}")
    await interaction.response.send_message(
        f"{member.mention} has been muted for {duration}. Reason: {reason_text}",
        ephemeral=False,
    )


@bot.tree.command(name="warn", description="Issue a formal warning to a member.")
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(member="Member to warn", reason="Reason for the warning")
@app_commands.checks.has_permissions(manage_messages=True)
async def slash_warn(
    interaction: discord.Interaction,
    member: discord.Member,
    reason: str | None = None,
) -> None:
    guarded = await _guard_interaction_moderator(interaction)
    if guarded is None:
        return
    config, actor = guarded
    _assert_actionable(actor, member)
    reason_text = reason or "No reason provided."
    count = _record_warning(
        guild_id=config.guild_id,
        user_id=member.id,
        moderator_id=actor.id,
        reason=reason_text,
    )
    await interaction.response.send_message(
        f"{member.mention} has been warned (warning #{count}). Reason: {reason_text}",
        ephemeral=True,
    )


@bot.tree.command(name="warnings", description="Show warnings recorded for a member.")
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(member="Member whose warnings you want to view")
@app_commands.checks.has_permissions(manage_messages=True)
async def slash_warnings(
    interaction: discord.Interaction, member: discord.Member
) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None:
        return
    entries = _get_warnings(config.guild_id, member.id)
    if not entries:
        await interaction.response.send_message(
            f"{member.mention} has no warnings on record.", ephemeral=True
        )
        return
    embed = discord.Embed(
        title=f"{BRAND_NAME} • Warnings for {member.display_name}",
        color=discord.Color.orange(),
        description=f"{len(entries)} warning(s) on file.",
    )
    for entry in entries[-5:]:
        timestamp = entry.get("timestamp", "unknown time")
        reason = entry.get("reason", "No reason provided.")
        moderator_id = entry.get("moderator_id")
        moderator_ref = f"<@{moderator_id}>" if moderator_id else "Unknown mod"
        embed.add_field(
            name=timestamp,
            value=f"{moderator_ref}: {reason}",
            inline=False,
        )
    embed.set_footer(text=BRAND_NAME)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(
    name="selfroles",
    description="Create a self-role panel with up to six roles.",
)
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(
    channel="Channel where the panel should be posted",
    role1="First role option",
    role2="Second role option (optional)",
    role3="Third role option (optional)",
    role4="Fourth role option (optional)",
    role5="Fifth role option (optional)",
    role6="Sixth role option (optional)",
)
@app_commands.checks.has_permissions(manage_roles=True)
@app_commands.checks.bot_has_permissions(manage_roles=True)
async def selfroles(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
    role1: discord.Role,
    role2: discord.Role | None = None,
    role3: discord.Role | None = None,
    role4: discord.Role | None = None,
    role5: discord.Role | None = None,
    role6: discord.Role | None = None,
) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None:
        return

    if channel.guild.id != config.guild_id:
        await interaction.response.send_message(
            "Please pick a channel from this server.",
            ephemeral=True,
        )
        return

    roles = [role for role in (role1, role2, role3, role4, role5, role6) if role]
    if not roles:
        await interaction.response.send_message(
            "Provide at least one role to include in the panel.",
            ephemeral=True,
        )
        return

    role_ids = [role.id for role in roles]
    view = SelfRoleView(role_ids, interaction.guild)
    embed = _build_self_role_embed(roles)

    try:
        message = await channel.send(embed=embed, view=view)
    except discord.HTTPException as exc:
        await interaction.response.send_message(
            f"I could not post the panel: {exc}",
            ephemeral=True,
        )
        return

    entry = {
        "guild_id": interaction.guild.id,
        "channel_id": channel.id,
        "message_id": message.id,
        "roles": role_ids,
    }
    _SELF_ROLE_CONFIGS.append(entry)
    _save_self_role_configs()
    _register_self_role_view(entry)

    await interaction.response.send_message(
        f"Self-role panel posted in {channel.mention}.",
        ephemeral=True,
    )


SETUP_TARGET_GROUPS: dict[str, Tuple[str, ...]] = {
    "ticket": ("ticket",),
    "support": ("support",),
    "roles": ("roles",),
    "channels": ("channels",),
    "category": ("category",),
    "server": ("roles", "channels", "category"),
    "all": ("ticket", "support", "roles", "channels", "category"),
}


SETUP_EXECUTORS: dict[str, Callable[[discord.Guild], Awaitable[str]]] = {
    "ticket": _setup_ticket_channels,
    "support": _setup_application_channels,
    "roles": _setup_support_roles,
    "channels": _setup_channel_bundle,
    "category": _setup_important_category,
}


@bot.tree.command(
    name="setup",
    description="Bootstrap tickets, roles, and channels (emoji︱name style).",
)
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(target="Which part to set up? Defaults to ALL.")
@app_commands.choices(
    target=[
        app_commands.Choice(name="Ticket", value="ticket"),
        app_commands.Choice(name="Support/App", value="support"),
        app_commands.Choice(name="Roles", value="roles"),
        app_commands.Choice(name="Channels", value="channels"),
        app_commands.Choice(name="Category", value="category"),
        app_commands.Choice(name="Server Bundle", value="server"),
        app_commands.Choice(name="ALL", value="all"),
    ]
)
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.checks.bot_has_permissions(
    manage_channels=True,
    manage_roles=True,
    send_messages=True,
    manage_threads=True,
    create_private_threads=True,
)
async def setup_command(
    interaction: discord.Interaction, target: app_commands.Choice[str] | None = None
) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None:
        return
    selection = target.value if target else "all"
    steps = SETUP_TARGET_GROUPS.get(selection, ("ticket",))
    await interaction.response.defer(thinking=True, ephemeral=True)
    results: list[str] = []
    for step in steps:
        executor = SETUP_EXECUTORS.get(step)
        if executor is None:
            continue
        try:
            message = await executor(interaction.guild)
        except discord.HTTPException as exc:
            LOGGER.error("Setup step %s failed: %s", step, exc)
            message = f"{step.title()}: failed ({exc})"
        results.append(f"• {message}")
    if any(step in steps for step in ("ticket", "support")):
        try:
            await _ensure_support_panel(interaction.guild, force_refresh=True)
            results.append("• Support panel refreshed.")
        except discord.HTTPException as exc:
            LOGGER.error("Failed to refresh support panel during setup: %s", exc)
            results.append(f"• Support panel refresh failed: {exc}")
        try:
            await _ensure_application_panel(interaction.guild, force_refresh=True)
            results.append("• Application panel refreshed.")
        except discord.HTTPException as exc:
            LOGGER.error("Failed to refresh application panel during setup: %s", exc)
            results.append(f"• Application panel refresh failed: {exc}")
    await interaction.followup.send("\n".join(results), ephemeral=True)


@bot.tree.command(
    name="ticket_panel",
    description="Repost the support ticket panel in the configured channel.",
)
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.checks.bot_has_permissions(
    send_messages=True,
    create_private_threads=True,
    manage_threads=True,
)
async def ticket_panel(interaction: discord.Interaction) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None:
        return
    if not config.support_channel_id:
        await interaction.response.send_message(
            "Set DISCORD_SUPPORT_CHANNEL_ID before refreshing the panel.",
            ephemeral=True,
        )
        return
    await interaction.response.defer(thinking=True, ephemeral=True)
    message = await _ensure_support_panel(interaction.guild, force_refresh=True)
    if message is None:
        await interaction.followup.send(
            "I could not post the support panel. Check my permissions and logs.",
            ephemeral=True,
        )
        return
    await interaction.followup.send(
        f"Support panel posted in {message.channel.mention}.",
        ephemeral=True,
    )


@bot.tree.command(
    name="application_panel",
    description="Repost the application dropdown in the configured apply-here channel.",
)
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.checks.bot_has_permissions(
    send_messages=True,
    create_private_threads=True,
    manage_threads=True,
)
async def application_panel(interaction: discord.Interaction) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None:
        return
    panel_state = _ticket_panel_store(interaction.guild.id)
    if not (
        config.application_channel_id
        or _coerce_int_id(panel_state.get("application_channel_id"))
    ):
        await interaction.response.send_message(
            "Set DISCORD_APPLICATION_CHANNEL_ID or run /setup support before refreshing the panel.",
            ephemeral=True,
        )
        return
    await interaction.response.defer(thinking=True, ephemeral=True)
    message = await _ensure_application_panel(
        interaction.guild,
        force_refresh=True,
    )
    if message is None:
        await interaction.followup.send(
            "I could not post the application panel. Check my permissions and logs.",
            ephemeral=True,
        )
        return
    await interaction.followup.send(
        f"Application panel posted in {message.channel.mention}.",
        ephemeral=True,
    )


@bot.tree.command(name="ticket_close", description="Close an open support ticket.")
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(
    thread="Ticket thread to close (defaults to the current thread)",
    reason="Optional reason that will be posted in the ticket",
)
async def ticket_close(
    interaction: discord.Interaction,
    thread: discord.Thread | None = None,
    reason: str | None = None,
) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None:
        return
    if not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message(
            "This command must be used inside the server.",
            ephemeral=True,
        )
        return
    target_thread = thread
    if target_thread is None:
        if isinstance(interaction.channel, discord.Thread):
            target_thread = interaction.channel
        else:
            await interaction.response.send_message(
                "Provide which ticket to close or run this from inside it.",
                ephemeral=True,
            )
            return
    if target_thread.guild.id != interaction.guild.id:
        await interaction.response.send_message(
            "That thread belongs to a different server.",
            ephemeral=True,
        )
        return
    entry = _get_ticket_entry_by_thread(target_thread.guild.id, target_thread.id)
    if not entry:
        await interaction.response.send_message(
            "I don't have any record of that thread as a ticket.",
            ephemeral=True,
        )
        return
    ticket_type: TicketType = entry.get("ticket_type", "support")
    is_owner = entry.get("user_id") == interaction.user.id
    if not (is_owner or _is_support_agent(interaction.user, config)):
        await interaction.response.send_message(
            "Only the ticket opener or the support team can close it.",
            ephemeral=True,
        )
        return
    closed = await _close_ticket_thread(
        target_thread,
        actor=interaction.user,
        reason=reason,
    )
    if not closed:
        await interaction.response.send_message(
            "That ticket is already closed.",
            ephemeral=True,
        )
        return
    await interaction.response.send_message(
        f"{_ticket_type_display(ticket_type).title()} closed: {target_thread.mention}",
        ephemeral=True,
    )


@bot.tree.error
async def on_app_command_error(
    interaction: discord.Interaction, error: app_commands.AppCommandError
) -> None:
    if isinstance(error, app_commands.errors.MissingPermissions):
        message = "You are missing the required permissions for this command."
    elif isinstance(error, app_commands.errors.BotMissingPermissions):
        missing = ", ".join(error.missing_permissions)
        message = f"I am missing required permissions: {missing}"
    elif isinstance(error, app_commands.errors.CheckFailure):
        message = "You cannot run this command in this context."
    elif isinstance(error, app_commands.errors.CommandInvokeError):
        LOGGER.exception("Slash command raised: %s", error)
        message = "An unexpected error occurred while running this command."
    else:
        LOGGER.exception("Unhandled slash command error: %s", error)
        message = "Something went wrong while handling that command."

    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True)
    else:
        await interaction.response.send_message(message, ephemeral=True)


if __name__ == "__main__":
    _config = BotConfig.from_env()
    bot.run(_config.token)
