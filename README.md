# JustGames Digital Bot

Discord community hub for JustGames Digital. It posts a welcome and rules panel with configurable links and images, and continues to host scheduled game sessions with interactive session cards, attendee threads, reminders, and start/end notifications.

## Setup

1. Create a Discord application and bot, then copy its token.
2. Copy `.env.example` to `.env` and fill in `DISCORD_TOKEN`.
3. Set `GUILD_ID` while developing for faster command synchronization. Leave it empty for global commands.
4. Install dependencies:

   ```powershell
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   pip install -r requirements-dev.txt
   ```

5. Start the bot:

   ```powershell
   python bot.py
   ```

The SQLite database is created at `DB_PATH` on first startup.

## Community Welcome

In the channel where the welcome should appear, run `/community welcome` (requires **Manage Server**). The bot posts a public welcome and rules panel with the banners shown above each panel.

Everything is configured in code, not in the command:

- Banners: put `welcome_banner.png` and `rules_banner.png` (png/jpg/jpeg/webp/gif) in `assets/community/`. Missing banners are skipped.
- Links, welcome text, rules, and FAQ: edit `community_content.py`. Empty URLs hide their button.
- The **Rules** and **FAQ** buttons reply privately to whoever clicks them, in the same channel.

## Hosting Sessions

- **Post:** `/session host` opens a private panel. Each post shows its session ID at the bottom, and the bot also creates a matching Discord event (Events tab) that it starts, ends or cancels along with the session.
- **Your timezone:** run `/session timezone <zone>` once (for example `Europe/Amsterdam`). Times you type when hosting or changing a session are then in your own time instead of UTC.
- **Manage:** `/session settings <id>` lets the host, co-hosts and administrators edit the details, start time, server, teams or player limit, or cancel. Edits update the post and the Discord event.
- **Co-hosts:** `/session cohost add|remove|list <id>`. The host or an administrator picks co-hosts; co-hosts can use every host command for that session and join its private thread.
- **Waitlist:** when a session (or a team) is full, Join puts players on a waitlist. When a spot opens (someone leaves, is kicked, says they can't come, or the limit grows), the next person moves in automatically and gets a DM.
- **Check-ins:** 24 hours and 5 hours before the start, players who haven't confirmed get a DM with **I'm coming** and **Can't make it**. Can't make it frees their spot for the waitlist. Hosts see who confirmed with `/session players <id>`. Moving the start time resets check-ins.
- **Feedback:** when a host runs `/session end`, each player gets a DM to rate the session 1–5 stars and optionally leave a comment. Ratings are anonymous. Hosts, co-hosts and administrators see the average, the spread and the comments with `/session feedback <id>`.

## Hidden Session Admins

Run `/session adminrole <role>` (administrators only). Members with that role who click **Join** are added as hidden admins. They don't count toward the player limit or appear on the roster, but they still get the session DMs and the private thread. Hosts and administrators can see them with `/session hidden <id>`. Run `/session adminrole` with no role to turn hidden admins off; everyone then joins as a normal player.

## Ping Guard

`/noping add <user>`, `/noping remove <user>` and `/noping list` (administrators only) manage one AutoMod rule, **No pings (bot)**. The rule blocks any message that @mentions a protected user before it is sent and shows the sender a warning. Reply-pings (Reply with @ ON) can't be blocked, so the bot answers them with a warning that deletes itself. Up to 10 users can be protected. Administrators and members with Manage Server are exempt from AutoMod.

## Discord Permissions

The bot needs permission to:

- Send messages, use Components V2, and attach files (for welcome banners).
- Create public and private threads, manage thread members, and send messages in threads.
- Manage messages in session threads so non-attendees can be removed.
- Send direct messages to attendees.
- **Manage Server**, to create and edit the ping-guard AutoMod rule.
- **Create Events** (and Manage Events), to create and update a Discord event for each session.
- Give the Support Team role **View Channel** and **Send Messages in Threads** in the
  ticket parent channel.

## Project Layout

```text
bot.py                 Application startup and cog loading
cogs/community.py      Community welcome and rules panels
community_content.py   Welcome/rules/FAQ text, links (edit this)
assets/community/      Welcome and rules banner images
cogs/sessions.py       Session commands, views, notifications, and scheduler
database.py            SQLite persistence
session_logic.py       Pure validation and date helpers
checks.py              Host permission checks
cogs/ping_guard.py     /noping AutoMod rule and reply-ping warnings
tests/                 Community, database, and session-logic tests
data/                  Runtime SQLite data
docs/                  Privacy policy and terms of service
```

## Deployment

Use a persistent volume for `DB_PATH`; the database must survive application restarts and redeploys. Install dependencies from `requirements.txt` and run `python bot.py`.