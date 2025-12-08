# Discord Bot - PvPHeroes | VRBW

A comprehensive Discord bot with autorole, moderation, self-roles, and support ticket features.

## Features

### 🎭 Auto Role Assignment
- Automatically assigns a configured role to new members
- Manual refresh command to reapply roles to all members
- Command: `/autorole_refresh`

### 👋 Welcome Messages
- Beautiful welcome embeds for new members
- Shows member count and ordinal position
- Configurable welcome channel

### 🛡️ Moderation System
- **Ban**: `/ban <member> [reason]` - Ban a member from the server
- **Kick**: `/kick <member> [reason]` - Kick a member from the server
- **Mute**: `/mute <member> <duration> [reason]` - Timeout a member (supports s/m/h/d format)
- **Warn**: `/warn <member> [reason]` - Issue a formal warning
- **Warnings**: `/warnings <member>` - View warning history
- Automatic language filter with configurable forbidden words
- Warning tracking with timestamps and moderator attribution

### 🎨 Self-Role System
- Create interactive role panels with up to 6 roles
- Users can toggle roles by clicking buttons
- Command: `/selfroles <channel> <role1> [role2] ... [role6]`
- Persistent views that survive bot restarts

### 🎫 Support Ticket System
- **Create Ticket Panel**: `/ticket_panel <channel> [category] [support_role]`
  - Interactive panel where users can open tickets
  - Creates private channels for each ticket
  - Automatic ticket numbering
  - Optional category and support role configuration
  
- **Manage Tickets**:
  - `/ticket_close` - Close the current ticket (auto-deletes after 10 seconds)
  - `/ticket_add <user>` - Add a user to the current ticket
  - `/ticket_remove <user>` - Remove a user from the current ticket
  - Close button in ticket channels for quick access

- **Features**:
  - Private ticket channels with proper permissions
  - Only ticket owner and support staff can see tickets
  - Automatic ticket archiving
  - Sequential ticket numbering (ticket-0001, ticket-0002, etc.)
  - Persistent across bot restarts

## Setup

### Requirements
- Python 3.10+
- discord.py 2.0+
- python-dotenv

### Installation

1. Clone the repository
2. Install dependencies:
```bash
pip install -r requirements.txt
```

3. Configure environment variables in `.env`:
```env
DISCORD_TOKEN=your_bot_token_here
DISCORD_GUILD_ID=1443680950952394784
DISCORD_ROLE_ID=1444126866746245253
DISCORD_WELCOME_CHANNEL_ID=1444126854553403442
```

4. Run the bot:
```bash
python bot.py
```

## Configuration

### Environment Variables

| Variable | Description | Required |
|----------|-------------|----------|
| `DISCORD_TOKEN` | Bot token from Discord Developer Portal | Yes |
| `DISCORD_GUILD_ID` | Server ID where the bot operates | Yes |
| `DISCORD_ROLE_ID` | Default role ID for autorole | Yes |
| `DISCORD_WELCOME_CHANNEL_ID` | Channel ID for welcome messages | No |

### Data Storage

The bot stores data in JSON files in the `data/` directory:
- `warnings.json` - Warning records
- `self_roles.json` - Self-role panel configurations
- `tickets.json` - Active and closed tickets
- `ticket_panels.json` - Ticket panel configurations

## Permissions

The bot requires the following Discord permissions:
- Manage Roles
- Manage Channels
- Kick Members
- Ban Members
- Moderate Members (Timeout)
- Manage Messages
- Send Messages
- Embed Links
- Attach Files
- Read Message History
- View Channels

## Usage Examples

### Setting Up Tickets

1. Create a ticket panel:
```
/ticket_panel channel:#support category:Support support_role:@Support Team
```

2. Users click "Create Ticket" button to open a private ticket

3. Staff can manage tickets:
```
/ticket_add @User
/ticket_remove @User
/ticket_close
```

### Setting Up Self-Roles

```
/selfroles channel:#roles role1:@Gamer role2:@Artist role3:@Developer
```

### Moderation

```
/warn @User Spam in general chat
/mute @User 30m Excessive caps
/kick @User Breaking rule 3
/ban @User Repeated violations
```

## Customization

### Brand Name
Change `BRAND_NAME` in `bot.py` to customize embed footers and titles:
```python
BRAND_NAME = "Your Server Name"
```

### Forbidden Words
Edit the `FORBIDDEN_WORDS` list in `bot.py` to customize the automod filter:
```python
FORBIDDEN_WORDS = [
    "word1",
    "word2",
    # Add your words here
]
```

## Support

For issues or questions, create a ticket using the bot's ticket system or open an issue on GitHub.

## License

This project is provided as-is for the PvPHeroes | VRBW community.
