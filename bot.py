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
from typing import Any, Dict, List, Optional, Tuple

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
TICKETS_FILE = DATA_DIR / "tickets.json"
TICKET_PANELS_FILE = DATA_DIR / "ticket_panels.json"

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


def _load_ticket_store() -> Dict[str, Dict[str, dict[str, Any]]]:
    """Load persisted ticket state.

    Format:
      { "<guild_id>": { "<user_id>": {"channel_id": int, "created_at": str} } }
    """
    DATA_DIR.mkdir(exist_ok=True)
    if TICKETS_FILE.exists():
        try:
            with TICKETS_FILE.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
                if isinstance(data, dict):
                    return data  # type: ignore[return-value]
        except json.JSONDecodeError as exc:
            LOGGER.warning("Failed to parse tickets file: %s", exc)
    return {}


def _save_ticket_store() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    with TICKETS_FILE.open("w", encoding="utf-8") as handle:
        json.dump(_TICKETS, handle, indent=2)


_TICKETS: Dict[str, Dict[str, dict[str, Any]]] = _load_ticket_store()


def _get_open_ticket_channel_id(guild_id: int, user_id: int) -> int | None:
    entry = _TICKETS.get(str(guild_id), {}).get(str(user_id))
    if not entry:
        return None
    channel_id = entry.get("channel_id")
    if isinstance(channel_id, int):
        return channel_id
    try:
        return int(channel_id)
    except (TypeError, ValueError):
        return None


def _set_open_ticket_channel_id(guild_id: int, user_id: int, channel_id: int) -> None:
    guild_key = str(guild_id)
    user_key = str(user_id)
    guild_tickets = _TICKETS.setdefault(guild_key, {})
    guild_tickets[user_key] = {
        "channel_id": channel_id,
        "created_at": datetime.utcnow().isoformat() + "Z",
    }
    _save_ticket_store()


def _clear_open_ticket_channel_id(guild_id: int, user_id: int) -> None:
    guild_key = str(guild_id)
    user_key = str(user_id)
    guild_tickets = _TICKETS.get(guild_key)
    if not guild_tickets:
        return
    guild_tickets.pop(user_key, None)
    if not guild_tickets:
        _TICKETS.pop(guild_key, None)
    _save_ticket_store()


def _load_ticket_panel_store() -> List[dict[str, Any]]:
    DATA_DIR.mkdir(exist_ok=True)
    if TICKET_PANELS_FILE.exists():
        try:
            with TICKET_PANELS_FILE.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
                if isinstance(data, list):
                    return data  # type: ignore[return-value]
        except json.JSONDecodeError as exc:
            LOGGER.warning("Failed to parse ticket panels file: %s", exc)
    return []


def _save_ticket_panel_store() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    with TICKET_PANELS_FILE.open("w", encoding="utf-8") as handle:
        json.dump(_TICKET_PANELS, handle, indent=2)


_TICKET_PANELS: List[dict[str, Any]] = _load_ticket_panel_store()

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
    ticket_category_id: int | None = None
    staff_role_ids: tuple[int, ...] = ()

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
            default=None,
            required=False,
        )
        support_team_role_id = _coerce_int(
            "DISCORD_SUPPORT_TEAM_ROLE_ID",
            default=None,
            required=False,
        )
        ticket_category_id = _coerce_int(
            "DISCORD_TICKET_CATEGORY_ID",
            default=None,
            required=False,
        )

        raw_staff_ids = (os.environ.get("DISCORD_STAFF_ROLE_IDS") or "").strip()
        staff_role_ids: tuple[int, ...] = ()
        if raw_staff_ids:
            parsed: list[int] = []
            for chunk in re.split(r"[,\s]+", raw_staff_ids):
                if not chunk:
                    continue
                try:
                    parsed.append(int(chunk))
                except ValueError as exc:
                    raise RuntimeError(
                        "DISCORD_STAFF_ROLE_IDS must be a comma-separated list of role IDs."
                    ) from exc
            staff_role_ids = tuple(dict.fromkeys(parsed))
        return cls(
            token=token,
            guild_id=guild_id or 0,
            role_id=role_id or 0,
            welcome_channel_id=welcome_channel_id,
            support_channel_id=support_channel_id,
            support_team_role_id=support_team_role_id,
            ticket_category_id=ticket_category_id,
            staff_role_ids=staff_role_ids,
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


async def _resolve_support_team_role(guild: discord.Guild) -> discord.Role | None:
    config = _require_config()
    role_id = config.support_team_role_id
    if not role_id:
        return None
    role = guild.get_role(role_id)
    if role is not None:
        return role
    try:
        return await guild.fetch_role(role_id)
    except discord.HTTPException:
        return None


async def _resolve_ticket_category(guild: discord.Guild) -> discord.CategoryChannel | None:
    config = _require_config()
    category_id = config.ticket_category_id
    if category_id:
        category = guild.get_channel(category_id)
        if isinstance(category, discord.CategoryChannel):
            return category
        try:
            fetched = await guild.fetch_channel(category_id)
            if isinstance(fetched, discord.CategoryChannel):
                return fetched
        except discord.HTTPException:
            return None

    # If no explicit category is configured, try to infer it from the support channel.
    if config.support_channel_id:
        support = guild.get_channel(config.support_channel_id)
        if support is None:
            try:
                support = await guild.fetch_channel(config.support_channel_id)
            except discord.HTTPException:
                support = None
        if isinstance(support, discord.TextChannel) and support.category:
            return support.category
    return None


def _ticket_channel_name(user_id: int) -> str:
    return f"ticket-{user_id}"


async def _create_or_get_ticket_channel(
    guild: discord.Guild, user: discord.Member
) -> tuple[discord.TextChannel, bool]:
    """Create a ticket channel for the user, or return an existing one."""
    config = _require_config()

    existing_id = _get_open_ticket_channel_id(guild.id, user.id)
    if existing_id:
        channel = guild.get_channel(existing_id)
        if isinstance(channel, discord.TextChannel):
            return channel, False
        try:
            fetched = await guild.fetch_channel(existing_id)
            if isinstance(fetched, discord.TextChannel):
                return fetched, False
        except discord.HTTPException:
            # Stale record - fall through to create a new ticket.
            _clear_open_ticket_channel_id(guild.id, user.id)

    # Double-check by name in case we restarted and lost in-memory cache.
    for channel in guild.text_channels:
        if channel.name == _ticket_channel_name(user.id):
            _set_open_ticket_channel_id(guild.id, user.id, channel.id)
            return channel, False

    support_role = await _resolve_support_team_role(guild)
    overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        user: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            attach_files=True,
            embed_links=True,
        ),
    }
    if support_role:
        overwrites[support_role] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_messages=True,
        )

    category = await _resolve_ticket_category(guild)
    channel = await guild.create_text_channel(
        name=_ticket_channel_name(user.id),
        overwrites=overwrites,
        category=category,
        topic=f"Support ticket for {user} (user_id={user.id}) • created {datetime.utcnow().isoformat()}Z",
        reason="Ticket created",
    )
    _set_open_ticket_channel_id(guild.id, user.id, channel.id)
    return channel, True


def _is_ticket_channel(channel: discord.abc.GuildChannel | None) -> bool:
    return isinstance(channel, discord.TextChannel) and channel.name.startswith("ticket-")


async def _ticket_actor_and_owner(
    interaction: discord.Interaction,
) -> tuple[discord.Member, int] | None:
    if interaction.guild is None or not isinstance(interaction.user, discord.Member):
        return None
    if interaction.channel is None or not _is_ticket_channel(interaction.channel):
        return None
    match = re.match(r"^ticket-(\d+)$", interaction.channel.name)
    if not match:
        return None
    return interaction.user, int(match.group(1))


def _has_staff_access(member: discord.Member, *, config: BotConfig) -> bool:
    if config.staff_role_ids:
        return any(role.id in config.staff_role_ids for role in member.roles)
    # Fallback: allow moderators by permission if staff roles are not configured.
    return member.guild_permissions.manage_messages or member.guild_permissions.administrator


class TicketCreateButton(discord.ui.Button):
    def __init__(self) -> None:
        super().__init__(
            label="Create Ticket",
            style=discord.ButtonStyle.primary,
            custom_id="ticket:create",
        )

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        config = await _guard_interaction_in_guild(interaction)
        if config is None or interaction.guild is None:
            return
        if not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "This action can only be used inside the server.",
                ephemeral=True,
            )
            return

        try:
            channel, created = await _create_or_get_ticket_channel(
                interaction.guild, interaction.user
            )
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"I couldn't create your ticket channel: {exc}",
                ephemeral=True,
            )
            return

        if created:
            try:
                await channel.send(
                    f"{interaction.user.mention} Thanks! A support team member will be with you shortly.",
                    allowed_mentions=discord.AllowedMentions(users=True, roles=True),
                )
            except discord.HTTPException:
                pass

        await interaction.response.send_message(
            f"✅ Your ticket is ready: {channel.mention}",
            ephemeral=True,
        )


class TicketCreateView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(TicketCreateButton())


def _register_ticket_panel_view(entry: dict[str, Any]) -> None:
    bot.add_view(TicketCreateView(), message_id=entry.get("message_id"))


def _build_ticket_panel_embed() -> discord.Embed:
    embed = discord.Embed(
        title="Support Tickets",
        description="Need help? Click the button below to create a private support ticket.",
        color=discord.Color.blurple(),
    )
    embed.set_footer(text=f"{BRAND_NAME} • Support")
    return embed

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
        for entry in _TICKET_PANELS:
            _register_ticket_panel_view(entry)
        _SELF_ROLE_VIEWS_REGISTERED = True
    if not _TREE_SYNCED:
        try:
            await bot.tree.sync(guild=discord.Object(id=config.guild_id))
            _TREE_SYNCED = True
            LOGGER.info("Slash commands synced for guild %s", config.guild_id)
        except discord.HTTPException as exc:
            LOGGER.error("Failed to sync slash commands: %s", exc)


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


@bot.tree.command(name="ping", description="Check if the bot is responding.")
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
async def slash_ping(interaction: discord.Interaction) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None:
        return
    latency_ms = int(bot.latency * 1000)
    await interaction.response.send_message(f"Pong! ({latency_ms}ms)", ephemeral=True)


@bot.tree.command(name="staff", description="Ping staff roles (staff only).")
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(message="Optional message to include")
async def slash_staff(interaction: discord.Interaction, message: str | None = None) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None:
        return
    if not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message(
            "This command can only be used inside the server.",
            ephemeral=True,
        )
        return

    if not _has_staff_access(interaction.user, config=config):
        await interaction.response.send_message(
            "❌ You are not allowed to use this command.",
            ephemeral=True,
        )
        return

    role_mentions: list[str] = []
    for role_id in config.staff_role_ids:
        role = interaction.guild.get_role(role_id)
        if role:
            role_mentions.append(role.mention)
    if not role_mentions:
        # If staff roles aren't configured, fall back to a generic alert without ping.
        role_mentions.append("**Staff**")

    content = "🚨 **Staff Notification** 🚨\n" + " ".join(role_mentions)
    if message:
        content += f"\n\n{message}"
    await interaction.response.send_message(
        content,
        allowed_mentions=discord.AllowedMentions(roles=True),
    )


@bot.tree.command(name="ticket", description="Create a support ticket.")
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
async def slash_ticket(interaction: discord.Interaction) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None:
        return
    if not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message(
            "This command can only be used inside the server.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(thinking=True, ephemeral=True)
    try:
        channel, created = await _create_or_get_ticket_channel(interaction.guild, interaction.user)
    except discord.HTTPException as exc:
        await interaction.followup.send(f"I couldn't create your ticket: {exc}", ephemeral=True)
        return

    if created:
        try:
            await channel.send(
                f"{interaction.user.mention} Thanks! Please describe your issue and a support team member will respond.",
                allowed_mentions=discord.AllowedMentions(users=True, roles=True),
            )
        except discord.HTTPException:
            pass

    await interaction.followup.send(f"✅ Your ticket is ready: {channel.mention}", ephemeral=True)


@bot.tree.command(name="ticketpanel", description="Post a ticket panel with a Create Ticket button.")
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(channel="Channel where the panel should be posted")
@app_commands.checks.has_permissions(manage_channels=True)
async def slash_ticketpanel(interaction: discord.Interaction, channel: discord.TextChannel) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None:
        return
    if channel.guild.id != config.guild_id:
        await interaction.response.send_message(
            "Please pick a channel from this server.",
            ephemeral=True,
        )
        return

    embed = _build_ticket_panel_embed()
    view = TicketCreateView()
    try:
        message = await channel.send(embed=embed, view=view)
    except discord.HTTPException as exc:
        await interaction.response.send_message(
            f"I could not post the ticket panel: {exc}",
            ephemeral=True,
        )
        return

    entry = {
        "guild_id": interaction.guild.id,
        "channel_id": channel.id,
        "message_id": message.id,
    }
    _TICKET_PANELS.append(entry)
    _save_ticket_panel_store()
    _register_ticket_panel_view(entry)

    await interaction.response.send_message(
        f"Ticket panel posted in {channel.mention}.",
        ephemeral=True,
    )


@bot.tree.command(name="ticket_close", description="Close the current ticket (ticket owner or staff).")
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(reason="Optional reason for closing")
async def slash_ticket_close(interaction: discord.Interaction, reason: str | None = None) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None or interaction.channel is None:
        return
    if not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message(
            "This command can only be used inside the server.",
            ephemeral=True,
        )
        return
    if not _is_ticket_channel(interaction.channel):
        await interaction.response.send_message(
            "This command must be used inside a ticket channel.",
            ephemeral=True,
        )
        return

    parsed = await _ticket_actor_and_owner(interaction)
    if parsed is None:
        await interaction.response.send_message(
            "This doesn't look like a ticket channel I can manage.",
            ephemeral=True,
        )
        return
    actor, owner_id = parsed
    is_owner = actor.id == owner_id
    is_staff = _has_staff_access(actor, config=config)
    if not (is_owner or is_staff):
        await interaction.response.send_message(
            "❌ Only the ticket owner or staff can close this ticket.",
            ephemeral=True,
        )
        return

    channel = interaction.channel
    close_reason = reason or "No reason provided."
    await interaction.response.send_message("Closing ticket...", ephemeral=True)

    try:
        owner_member = interaction.guild.get_member(owner_id)
        _clear_open_ticket_channel_id(interaction.guild.id, owner_id)
        await channel.edit(
            name=f"closed-{owner_id}",
            reason=f"{actor} closed ticket - {close_reason}",
        )
        await channel.set_permissions(interaction.guild.default_role, view_channel=False)
        if owner_member:
            await channel.set_permissions(owner_member, view_channel=False)
        support_role = await _resolve_support_team_role(interaction.guild)
        if support_role:
            await channel.set_permissions(support_role, view_channel=True, send_messages=False)
        await channel.send(
            f"✅ Ticket closed by {actor.mention}. Reason: {close_reason}",
            allowed_mentions=discord.AllowedMentions(users=True),
        )
    except discord.HTTPException as exc:
        await interaction.followup.send(f"Failed to close the ticket: {exc}", ephemeral=True)


@bot.tree.command(name="ticket_add", description="Add a member to this ticket (staff only).")
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(member="Member to add")
async def slash_ticket_add(interaction: discord.Interaction, member: discord.Member) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None or interaction.channel is None:
        return
    if not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message("Guild only.", ephemeral=True)
        return
    if not _is_ticket_channel(interaction.channel):
        await interaction.response.send_message(
            "This command must be used inside a ticket channel.",
            ephemeral=True,
        )
        return
    if not _has_staff_access(interaction.user, config=config):
        await interaction.response.send_message(
            "❌ Staff only.",
            ephemeral=True,
        )
        return

    channel = interaction.channel
    try:
        await channel.set_permissions(
            member,
            view_channel=True,
            send_messages=True,
            read_message_history=True,
        )
    except discord.HTTPException as exc:
        await interaction.response.send_message(f"Failed to add member: {exc}", ephemeral=True)
        return
    await interaction.response.send_message(f"Added {member.mention} to this ticket.", ephemeral=True)


@bot.tree.command(name="ticket_remove", description="Remove a member from this ticket (staff only).")
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(member="Member to remove")
async def slash_ticket_remove(interaction: discord.Interaction, member: discord.Member) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None or interaction.channel is None:
        return
    if not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message("Guild only.", ephemeral=True)
        return
    if not _is_ticket_channel(interaction.channel):
        await interaction.response.send_message(
            "This command must be used inside a ticket channel.",
            ephemeral=True,
        )
        return
    if not _has_staff_access(interaction.user, config=config):
        await interaction.response.send_message(
            "❌ Staff only.",
            ephemeral=True,
        )
        return

    channel = interaction.channel
    try:
        await channel.set_permissions(member, overwrite=None)
    except discord.HTTPException as exc:
        await interaction.response.send_message(f"Failed to remove member: {exc}", ephemeral=True)
        return
    await interaction.response.send_message(
        f"Removed {member.mention} from this ticket.",
        ephemeral=True,
    )


@bot.tree.command(name="purge", description="Delete a number of messages from this channel.")
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(count="How many messages to delete (1-100)")
@app_commands.checks.has_permissions(manage_messages=True)
@app_commands.checks.bot_has_permissions(manage_messages=True)
async def slash_purge(interaction: discord.Interaction, count: app_commands.Range[int, 1, 100]) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.channel is None:
        return
    if not isinstance(interaction.channel, discord.TextChannel):
        await interaction.response.send_message("This command only works in text channels.", ephemeral=True)
        return
    await interaction.response.defer(thinking=True, ephemeral=True)
    try:
        deleted = await interaction.channel.purge(limit=count)
    except discord.HTTPException as exc:
        await interaction.followup.send(f"Failed to purge messages: {exc}", ephemeral=True)
        return
    await interaction.followup.send(f"Deleted {len(deleted)} message(s).", ephemeral=True)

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
