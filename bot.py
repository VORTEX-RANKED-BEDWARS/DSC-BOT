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
from typing import Any, Dict, List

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
                    data.setdefault("panels", {})
                    data.setdefault("tickets", {})
                    return data  # type: ignore[return-value]
        except json.JSONDecodeError as exc:
            LOGGER.warning("Failed to parse ticket store: %s", exc)
    return _default_ticket_state()


_TICKET_STATE: dict[str, Any] = _load_ticket_state()


def _save_ticket_state() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    with TICKET_STATE_FILE.open("w", encoding="utf-8") as handle:
        json.dump(_TICKET_STATE, handle, indent=2)


def _ticket_panel_store(guild_id: int) -> dict[str, Any]:
    panels = _TICKET_STATE.setdefault("panels", {})
    return panels.setdefault(str(guild_id), {})


def _ticket_thread_store(guild_id: int) -> Dict[str, Any]:
    tickets = _TICKET_STATE.setdefault("tickets", {})
    guild_bucket = tickets.setdefault(str(guild_id), {})
    return guild_bucket.setdefault("threads", {})


def _find_open_ticket_for_user(
    guild_id: int, user_id: int
) -> tuple[str, dict[str, Any]] | None:
    threads = _ticket_thread_store(guild_id)
    for thread_id, entry in threads.items():
        if entry.get("user_id") == user_id and entry.get("status") == "open":
            return thread_id, entry
    return None


def _get_ticket_entry_by_thread(
    guild_id: int, thread_id: int | str
) -> dict[str, Any] | None:
    threads = _ticket_thread_store(guild_id)
    return threads.get(str(thread_id))


def _record_ticket_open(
    guild_id: int, thread_id: int, user_id: int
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


@dataclass(frozen=True)
class BotConfig:
    token: str
    guild_id: int
    role_id: int
    welcome_channel_id: int | None = None
    support_channel_id: int | None = None
    support_team_role_id: int | None = None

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
        return cls(
            token=token,
            guild_id=guild_id or 0,
            role_id=role_id or 0,
            welcome_channel_id=welcome_channel_id,
            support_channel_id=support_channel_id,
            support_team_role_id=support_team_role_id,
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


class SupportTicketButton(discord.ui.Button):
    def __init__(self) -> None:
        super().__init__(
            label="Open Support Ticket",
            style=discord.ButtonStyle.primary,
            custom_id="support:open",
        )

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
        await _open_support_ticket(interaction, interaction.user, config)


class SupportTicketView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(SupportTicketButton())


def _get_support_role(
    guild: discord.Guild, config: BotConfig
) -> discord.Role | None:
    if not config.support_team_role_id:
        return None
    return guild.get_role(config.support_team_role_id)


def _build_support_panel_embed(
    guild: discord.Guild, support_role: discord.Role | None
) -> discord.Embed:
    role_line = (
        f"{support_role.mention} and the staff team"
        if support_role
        else "Our support team"
    )
    embed = discord.Embed(
        title="Need help?",
        description=(
            "Tap the button below to start a private thread with the support team. "
            "Explain the issue in as much detail as you can so we can respond quickly."
        ),
        color=discord.Color.green(),
    )
    embed.add_field(
        name="Who sees your ticket?",
        value=f"{role_line} will be notified right away.",
        inline=False,
    )
    embed.add_field(
        name="When to use tickets",
        value="Account issues, purchase questions, reports, or anything sensitive.",
        inline=False,
    )
    embed.set_footer(text=f"{BRAND_NAME} • Support desk")
    return embed


def _format_ticket_thread_name(member: discord.Member) -> str:
    base = re.sub(r"[^a-z0-9-]+", "-", member.name.lower())
    base = base.strip("-") or "ticket"
    name = f"{base}-{member.id}"
    return name[:90]


async def _resolve_support_channel(
    guild: discord.Guild,
) -> discord.TextChannel | None:
    config = _require_config()
    if not config.support_channel_id:
        return None
    channel = guild.get_channel(config.support_channel_id)
    if channel is None:
        try:
            channel = await guild.fetch_channel(config.support_channel_id)
        except discord.HTTPException as exc:
            LOGGER.error(
                "Failed to fetch support channel %s: %s",
                config.support_channel_id,
                exc,
            )
            return None
    if not isinstance(channel, discord.TextChannel):
        LOGGER.error("Configured support channel %s is not a text channel.", channel)
        return None
    me = guild.me
    perms = channel.permissions_for(me) if me else None
    if not perms or not perms.send_messages:
        LOGGER.error("Missing permission to send messages in %s", channel)
        return None
    if not perms.create_private_threads:
        LOGGER.error("Missing create_private_threads permission in %s", channel)
        return None
    return channel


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
    if not config.support_channel_id:
        return None
    channel = await _resolve_support_channel(guild)
    if channel is None:
        return None
    panel_state = _ticket_panel_store(guild.id)
    message_id = panel_state.get("message_id")
    if force_refresh and message_id:
        try:
            stale = await channel.fetch_message(message_id)
            await stale.delete()
        except discord.HTTPException:
            pass
        message_id = None
    if message_id:
        bot.add_view(SupportTicketView(), message_id=message_id)
        try:
            return await channel.fetch_message(message_id)
        except (discord.NotFound, discord.HTTPException):
            LOGGER.warning(
                "Stored support panel %s missing in %s, recreating.",
                message_id,
                channel,
            )
            message_id = None
    embed = _build_support_panel_embed(guild, _get_support_role(guild, config))
    message = await channel.send(embed=embed, view=SupportTicketView())
    bot.add_view(SupportTicketView(), message_id=message.id)
    panel_state["channel_id"] = channel.id
    panel_state["message_id"] = message.id
    _save_ticket_state()
    LOGGER.info(
        "Support ticket panel posted in %s (%s)",
        channel,
        channel.id,
    )
    return message


async def _open_support_ticket(
    interaction: discord.Interaction,
    member: discord.Member,
    config: BotConfig,
) -> None:
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message(
            "This action must be used inside the guild.",
            ephemeral=True,
        )
        return
    channel = await _resolve_support_channel(guild)
    if channel is None:
        await interaction.response.send_message(
            "Support is not configured yet. Please tell an administrator.",
            ephemeral=True,
        )
        return
    existing = _find_open_ticket_for_user(guild.id, member.id)
    if existing:
        thread_id, _ = existing
        thread = await _fetch_ticket_thread(guild, int(thread_id))
        if thread:
            await interaction.response.send_message(
                f"You already have an open ticket: {thread.mention}",
                ephemeral=True,
            )
            return
        _record_ticket_closed(
            guild.id,
            int(thread_id),
            closed_by=bot.user.id if bot.user else 0,
            reason="Ticket thread missing (auto cleanup)",
        )
    try:
        thread = await channel.create_thread(
            name=_format_ticket_thread_name(member),
            type=discord.ChannelType.private_thread,
            auto_archive_duration=10080,
            invitable=False,
            reason=f"Support ticket opened by {member}",
        )
    except discord.HTTPException as exc:
        LOGGER.error("Failed to create ticket for %s: %s", member, exc)
        await interaction.response.send_message(
            "I could not start a ticket thread. Please contact the moderators directly.",
            ephemeral=True,
        )
        return
    try:
        await thread.add_user(member)
    except discord.HTTPException as exc:
        LOGGER.warning("Failed adding %s to ticket %s: %s", member, thread.id, exc)
    support_role = _get_support_role(guild, config)
    _record_ticket_open(guild.id, thread.id, member.id)
    embed = discord.Embed(
        title="Support ticket opened",
        description=(
            "Thanks for reaching out! Share the details below and a support agent will reply."
        ),
        color=discord.Color.green(),
    )
    embed.add_field(name="Opened by", value=member.mention, inline=True)
    embed.set_footer(text=f"{BRAND_NAME} • Support desk")
    ping_parts = [member.mention]
    if support_role:
        ping_parts.append(support_role.mention)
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
    support_role = _get_support_role(member.guild, config)
    if support_role and support_role in member.roles:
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
        f"Ticket closed: {target_thread.mention}",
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
