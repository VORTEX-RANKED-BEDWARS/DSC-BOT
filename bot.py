"""Discord autorole bot.

This bot assigns the configured role to every new member who joins the
specified guild. It also exposes a manual command for administrators to
re-assign the autorole to all members.
"""
from __future__ import annotations
import asyncio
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
}

BRAND_NAME = "PvPHeroes | VRBW"

SUPPORT_ROLE_ID = 1444995538054418452

try:
    GUILD_SCOPE_ID = int(os.environ.get("DISCORD_GUILD_ID", "0")) or DEFAULT_CONFIG["guild_id"]
except ValueError:
    GUILD_SCOPE_ID = DEFAULT_CONFIG["guild_id"]
GUILD_OBJECT = discord.Object(id=GUILD_SCOPE_ID)
_TREE_SYNCED = False
_SELF_ROLE_VIEWS_REGISTERED = False
_TICKET_VIEWS_REGISTERED = False

DATA_DIR = Path("data")
WARNINGS_FILE = DATA_DIR / "warnings.json"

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
        return cls(
            token=token,
            guild_id=guild_id or 0,
            role_id=role_id or 0,
            welcome_channel_id=welcome_channel_id,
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


TICKETS_FILE = DATA_DIR / "tickets.json"
TICKET_PANELS_FILE = DATA_DIR / "ticket_panels.json"


def _load_tickets() -> Dict[str, Dict[str, dict[str, Any]]]:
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


def _save_tickets() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    with TICKETS_FILE.open("w", encoding="utf-8") as handle:
        json.dump(_TICKETS, handle, indent=2)


def _load_ticket_panels() -> list[dict[str, Any]]:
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


def _save_ticket_panels() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    with TICKET_PANELS_FILE.open("w", encoding="utf-8") as handle:
        json.dump(_TICKET_PANELS, handle, indent=2)


_TICKETS: Dict[str, Dict[str, dict[str, Any]]] = _load_tickets()
_TICKET_PANELS: list[dict[str, Any]] = _load_ticket_panels()


def _get_ticket(guild_id: int, channel_id: int) -> dict[str, Any] | None:
    return _TICKETS.get(str(guild_id), {}).get(str(channel_id))


def _create_ticket(
    guild_id: int,
    channel_id: int,
    user_id: int,
    category_id: int | None = None,
) -> dict[str, Any]:
    ticket = {
        "guild_id": guild_id,
        "channel_id": channel_id,
        "user_id": user_id,
        "created_at": datetime.utcnow().isoformat() + "Z",
        "category_id": category_id,
        "closed": False,
        "closed_by": None,
        "closed_at": None,
    }
    guild_tickets = _TICKETS.setdefault(str(guild_id), {})
    guild_tickets[str(channel_id)] = ticket
    _save_tickets()
    return ticket


def _close_ticket(guild_id: int, channel_id: int, closed_by: int) -> None:
    ticket = _get_ticket(guild_id, channel_id)
    if ticket:
        ticket["closed"] = True
        ticket["closed_by"] = closed_by
        ticket["closed_at"] = datetime.utcnow().isoformat() + "Z"
        _save_tickets()


def _get_user_open_ticket(guild_id: int, user_id: int) -> dict[str, Any] | None:
    guild_tickets = _TICKETS.get(str(guild_id), {})
    for ticket in guild_tickets.values():
        if ticket.get("user_id") == user_id and not ticket.get("closed", False):
            return ticket
    return None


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
    message_id = entry.get("message_id")
    if message_id:
        bot.add_view(view, message_id=message_id)


def _register_self_role_buttons_global(role_ids: list[int], guild: discord.Guild | None) -> None:
    """Register individual self-role buttons globally for persistence.
    
    Since each button uses custom_id='selfrole:{role_id}', registering them
    globally ensures they work even if the message-specific view isn't loaded.
    """
    registered_ids = set()
    for role_id in role_ids:
        if role_id in registered_ids:
            continue
        registered_ids.add(role_id)
        label = "Role"
        if guild:
            role = guild.get_role(role_id)
            if role:
                label = role.name
        button = SelfRoleButton(role_id, label)
        view = discord.ui.View(timeout=None)
        view.add_item(button)
        bot.add_view(view)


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


class CreateTicketButton(discord.ui.Button):
    def __init__(self) -> None:
        super().__init__(
            label="Create Support Ticket",
            style=discord.ButtonStyle.primary,
            emoji="🎫",
            custom_id="create_ticket",
        )

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "This action can only be used inside the server.",
                ephemeral=True,
            )
            return

        config = _require_config()
        if interaction.guild.id != config.guild_id:
            await interaction.response.send_message(
                "This action can only be used in the configured server.",
                ephemeral=True,
            )
            return

        existing_ticket = _get_user_open_ticket(interaction.guild.id, interaction.user.id)
        if existing_ticket:
            try:
                channel = interaction.guild.get_channel(existing_ticket["channel_id"])
                if channel:
                    await interaction.response.send_message(
                        f"You already have an open ticket: {channel.mention}",
                        ephemeral=True,
                    )
                    return
            except Exception:
                pass

        await interaction.response.defer(ephemeral=True)

        try:
            category_id = None
            category = discord.utils.get(interaction.guild.categories, name="Tickets")
            if category is None:
                try:
                    category = await interaction.guild.create_category("Tickets")
                except discord.HTTPException:
                    pass
            if category:
                category_id = category.id

            overwrites = {
                interaction.guild.default_role: discord.PermissionOverwrite(view_channel=False),
                interaction.user: discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True,
                ),
                interaction.guild.me: discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    manage_messages=True,
                    read_message_history=True,
                ),
            }

            support_role = interaction.guild.get_role(SUPPORT_ROLE_ID)
            if support_role:
                overwrites[support_role] = discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True,
                    manage_messages=True,
                )

            channel_name = f"ticket-{interaction.user.name.lower().replace(' ', '-')[:20]}"
            channel = await interaction.guild.create_text_channel(
                channel_name,
                category=category,
                overwrites=overwrites,
            )

            ticket = _create_ticket(
                guild_id=interaction.guild.id,
                channel_id=channel.id,
                user_id=interaction.user.id,
                category_id=category_id,
            )

            embed = discord.Embed(
                title=f"{BRAND_NAME} • Support Ticket",
                description=(
                    f"Hello {interaction.user.mention}!\n\n"
                    "A staff member will assist you shortly. Please describe your issue or question below.\n\n"
                    "Use `/ticket_close` or the button below to close this ticket when your issue is resolved."
                ),
                color=discord.Color.green(),
            )
            embed.set_footer(text=BRAND_NAME)
            embed.timestamp = datetime.utcnow()

            view = TicketControlView()
            message = await channel.send(embed=embed, view=view)
            await channel.send(f"{interaction.user.mention} Support team will be with you shortly!")

            ticket["control_message_id"] = message.id
            _save_tickets()

            await interaction.followup.send(
                f"Ticket created: {channel.mention}",
                ephemeral=True,
            )
            LOGGER.info("Ticket created: %s for %s", channel.id, interaction.user)
        except discord.HTTPException as exc:
            await interaction.followup.send(
                f"Failed to create ticket: {exc}",
                ephemeral=True,
            )
            LOGGER.error("Failed to create ticket: %s", exc)


class TicketControlView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Close Ticket",
        style=discord.ButtonStyle.danger,
        emoji="🔒",
        custom_id="close_ticket",
    )
    async def close_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.guild is None or interaction.channel is None:
            return

        if not isinstance(interaction.user, discord.Member):
            return

        ticket = _get_ticket(interaction.guild.id, interaction.channel.id)
        if not ticket:
            await interaction.response.send_message(
                "This channel is not a ticket.",
                ephemeral=True,
            )
            return

        if ticket.get("closed", False):
            await interaction.response.send_message(
                "This ticket is already closed.",
                ephemeral=True,
            )
            return

        is_owner = ticket.get("user_id") == interaction.user.id
        is_staff = (
            interaction.user.guild_permissions.manage_channels
            or interaction.user.guild_permissions.administrator
        )
        support_role = interaction.guild.get_role(SUPPORT_ROLE_ID)
        is_support = support_role and support_role in interaction.user.roles

        if not (is_owner or is_staff or is_support):
            await interaction.response.send_message(
                "Only the ticket owner or staff can close this ticket.",
                ephemeral=True,
            )
            return

        _close_ticket(
            interaction.guild.id,
            interaction.channel.id,
            interaction.user.id,
        )

        embed = discord.Embed(
            title="Ticket Closed",
            description=(
                f"This ticket was closed by {interaction.user.mention}.\n\n"
                "The channel will be deleted in 10 seconds."
            ),
            color=discord.Color.red(),
        )
        embed.set_footer(text=BRAND_NAME)
        await interaction.response.send_message(embed=embed)

        await interaction.channel.send("Closing ticket in 10 seconds...")
        await asyncio.sleep(10)

        try:
            await interaction.channel.delete(reason="Ticket closed")
            LOGGER.info("Ticket channel deleted: %s", interaction.channel.id)
        except discord.HTTPException as exc:
            LOGGER.error("Failed to delete ticket channel: %s", exc)


class TicketPanelView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(CreateTicketButton())


def _build_ticket_panel_embed() -> discord.Embed:
    embed = discord.Embed(
        title=f"{BRAND_NAME} • Support Tickets",
        description=(
            "Need help? Create a support ticket by clicking the button below!\n\n"
            "Our support team will assist you as soon as possible."
        ),
        color=discord.Color.blurple(),
    )
    embed.set_footer(text=BRAND_NAME)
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
    global _TREE_SYNCED, _SELF_ROLE_VIEWS_REGISTERED, _TICKET_VIEWS_REGISTERED
    if not _SELF_ROLE_VIEWS_REGISTERED:
        all_role_ids = set()
        for entry in _SELF_ROLE_CONFIGS:
            _register_self_role_view(entry)
            role_ids = [int(role_id) for role_id in entry.get("roles", [])]
            all_role_ids.update(role_ids)
        if all_role_ids:
            guild = bot.get_guild(config.guild_id)
            _register_self_role_buttons_global(list(all_role_ids), guild)
        _SELF_ROLE_VIEWS_REGISTERED = True
        LOGGER.info("Self-role views registered for persistence (%d unique roles)", len(all_role_ids))
    if not _TICKET_VIEWS_REGISTERED:
        for entry in _TICKET_PANELS:
            bot.add_view(TicketPanelView(), message_id=entry.get("message_id"))
        for guild_id_str, guild_tickets in _TICKETS.items():
            for channel_id_str, ticket in guild_tickets.items():
                if not ticket.get("closed", False):
                    message_id = ticket.get("control_message_id")
                    if message_id:
                        bot.add_view(TicketControlView(), message_id=message_id)
        bot.add_view(TicketPanelView())
        bot.add_view(TicketControlView())
        _TICKET_VIEWS_REGISTERED = True
        LOGGER.info("Ticket views registered for persistence")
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
    _register_self_role_buttons_global(role_ids, interaction.guild)

    await interaction.response.send_message(
        f"Self-role panel posted in {channel.mention}.",
        ephemeral=True,
    )


@bot.tree.command(
    name="ticket_panel",
    description="Create a ticket panel in the specified channel.",
)
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(channel="Channel where the ticket panel should be posted")
@app_commands.checks.has_permissions(manage_channels=True)
async def ticket_panel(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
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

    view = TicketPanelView()
    embed = _build_ticket_panel_embed()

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
    }
    _TICKET_PANELS.append(entry)
    _save_ticket_panels()
    bot.add_view(TicketPanelView(), message_id=message.id)

    await interaction.response.send_message(
        f"Ticket panel posted in {channel.mention}.",
        ephemeral=True,
    )


@bot.tree.command(
    name="ticket_close",
    description="Close the current support ticket.",
)
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
async def ticket_close(interaction: discord.Interaction) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None or interaction.channel is None:
        return

    if not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message(
            "This command can only be used inside the guild.",
            ephemeral=True,
        )
        return

    ticket = _get_ticket(interaction.guild.id, interaction.channel.id)
    if not ticket:
        await interaction.response.send_message(
            "This channel is not a ticket.",
            ephemeral=True,
        )
        return

    if ticket.get("closed", False):
        await interaction.response.send_message(
            "This ticket is already closed.",
            ephemeral=True,
        )
        return

    is_owner = ticket.get("user_id") == interaction.user.id
    is_staff = (
        interaction.user.guild_permissions.manage_channels
        or interaction.user.guild_permissions.administrator
    )
    support_role = interaction.guild.get_role(SUPPORT_ROLE_ID)
    is_support = support_role and support_role in interaction.user.roles

    if not (is_owner or is_staff or is_support):
        await interaction.response.send_message(
            "Only the ticket owner or staff can close this ticket.",
            ephemeral=True,
        )
        return

    _close_ticket(
        interaction.guild.id,
        interaction.channel.id,
        interaction.user.id,
    )

    embed = discord.Embed(
        title="Ticket Closed",
        description=(
            f"This ticket was closed by {interaction.user.mention}.\n\n"
            "The channel will be deleted in 10 seconds."
        ),
        color=discord.Color.red(),
    )
    embed.set_footer(text=BRAND_NAME)
    await interaction.response.send_message(embed=embed)

    await interaction.channel.send("Closing ticket in 10 seconds...")
    await asyncio.sleep(10)

    try:
        await interaction.channel.delete(reason="Ticket closed")
        LOGGER.info("Ticket channel deleted: %s", interaction.channel.id)
    except discord.HTTPException as exc:
        LOGGER.error("Failed to delete ticket channel: %s", exc)


@bot.tree.command(
    name="ticket_add",
    description="Add a member to the current ticket.",
)
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(member="Member to add to the ticket")
async def ticket_add(
    interaction: discord.Interaction,
    member: discord.Member,
) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None or interaction.channel is None:
        return

    if not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message(
            "This command can only be used inside the guild.",
            ephemeral=True,
        )
        return

    ticket = _get_ticket(interaction.guild.id, interaction.channel.id)
    if not ticket:
        await interaction.response.send_message(
            "This channel is not a ticket.",
            ephemeral=True,
        )
        return

    if ticket.get("closed", False):
        await interaction.response.send_message(
            "This ticket is already closed.",
            ephemeral=True,
        )
        return

    is_staff = (
        interaction.user.guild_permissions.manage_channels
        or interaction.user.guild_permissions.administrator
    )
    support_role = interaction.guild.get_role(SUPPORT_ROLE_ID)
    is_support = support_role and support_role in interaction.user.roles

    if not (is_staff or is_support):
        await interaction.response.send_message(
            "Only staff or support team can add members to tickets.",
            ephemeral=True,
        )
        return

    try:
        await interaction.channel.set_permissions(
            member,
            view_channel=True,
            send_messages=True,
            read_message_history=True,
        )
        await interaction.response.send_message(
            f"{member.mention} has been added to this ticket.",
            ephemeral=False,
        )
        LOGGER.info("Added %s to ticket %s", member, interaction.channel.id)
    except discord.HTTPException as exc:
        await interaction.response.send_message(
            f"Failed to add member: {exc}",
            ephemeral=True,
        )


@bot.tree.command(
    name="ticket_remove",
    description="Remove a member from the current ticket.",
)
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
@app_commands.describe(member="Member to remove from the ticket")
async def ticket_remove(
    interaction: discord.Interaction,
    member: discord.Member,
) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None or interaction.channel is None:
        return

    if not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message(
            "This command can only be used inside the guild.",
            ephemeral=True,
        )
        return

    ticket = _get_ticket(interaction.guild.id, interaction.channel.id)
    if not ticket:
        await interaction.response.send_message(
            "This channel is not a ticket.",
            ephemeral=True,
        )
        return

    if ticket.get("user_id") == member.id:
        await interaction.response.send_message(
            "You cannot remove the ticket owner.",
            ephemeral=True,
        )
        return

    is_staff = (
        interaction.user.guild_permissions.manage_channels
        or interaction.user.guild_permissions.administrator
    )
    support_role = interaction.guild.get_role(SUPPORT_ROLE_ID)
    is_support = support_role and support_role in interaction.user.roles

    if not (is_staff or is_support):
        await interaction.response.send_message(
            "Only staff or support team can remove members from tickets.",
            ephemeral=True,
        )
        return

    try:
        await interaction.channel.set_permissions(
            member,
            view_channel=False,
        )
        await interaction.response.send_message(
            f"{member.mention} has been removed from this ticket.",
            ephemeral=False,
        )
        LOGGER.info("Removed %s from ticket %s", member, interaction.channel.id)
    except discord.HTTPException as exc:
        await interaction.response.send_message(
            f"Failed to remove member: {exc}",
            ephemeral=True,
        )


@bot.tree.command(
    name="ticket_info",
    description="Show information about the current ticket.",
)
@app_commands.guilds(GUILD_OBJECT)
@app_commands.guild_only()
async def ticket_info(interaction: discord.Interaction) -> None:
    config = await _guard_interaction_in_guild(interaction)
    if config is None or interaction.guild is None or interaction.channel is None:
        return

    ticket = _get_ticket(interaction.guild.id, interaction.channel.id)
    if not ticket:
        await interaction.response.send_message(
            "This channel is not a ticket.",
            ephemeral=True,
        )
        return

    user_id = ticket.get("user_id", 0)
    created_at = ticket.get("created_at", "Unknown")
    closed = ticket.get("closed", False)
    closed_by = ticket.get("closed_by")
    closed_at = ticket.get("closed_at")

    embed = discord.Embed(
        title=f"{BRAND_NAME} • Ticket Information",
        color=discord.Color.green() if not closed else discord.Color.red(),
    )
    embed.add_field(name="Ticket Owner", value=f"<@{user_id}>", inline=True)
    embed.add_field(name="Status", value="Closed" if closed else "Open", inline=True)
    embed.add_field(name="Created", value=created_at, inline=False)
    if closed:
        embed.add_field(name="Closed By", value=f"<@{closed_by}>" if closed_by else "Unknown", inline=True)
        embed.add_field(name="Closed At", value=closed_at or "Unknown", inline=True)
    embed.set_footer(text=BRAND_NAME)
    await interaction.response.send_message(embed=embed, ephemeral=True)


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
