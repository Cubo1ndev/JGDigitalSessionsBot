import random
import aiosqlite
from datetime import datetime, timedelta, timezone

MIN_SESSION_ID = 100_000_000
MAX_SESSION_ID = 999_999_999

_db_path: str = ""


def set_path(path: str) -> None:
    global _db_path
    _db_path = path


async def init_db() -> None:
    async with aiosqlite.connect(_db_path) as db:
        # WAL mode lets concurrent Join/Leave button clicks (each opening their own
        # connection) read/write without blocking each other as easily.
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id             INTEGER PRIMARY KEY,
                guild_id       TEXT    NOT NULL,
                channel_id     TEXT    NOT NULL,
                message_id     TEXT,
                thread_id      TEXT,
                banner_index   INTEGER,
                host_id        TEXT    NOT NULL,
                host_name      TEXT,
                company_name   TEXT    NOT NULL,
                max_players    INTEGER NOT NULL,
                start_time_utc TEXT    NOT NULL,
                status         TEXT    NOT NULL DEFAULT 'pending',
                description    TEXT,
                logo_url       TEXT,
                server_name    TEXT,
                server_code    TEXT,
                reminder_sent  INTEGER NOT NULL DEFAULT 0,
                start_dm_sent  INTEGER NOT NULL DEFAULT 0,
                event_id       TEXT,
                checkin_day_sent   INTEGER NOT NULL DEFAULT 0,
                checkin_hours_sent INTEGER NOT NULL DEFAULT 0
            )
        """)
        await _add_missing_columns(db, "sessions", {
            "description": "TEXT",
            "logo_url": "TEXT",
            "server_name": "TEXT",
            "server_code": "TEXT",
            "thread_id": "TEXT",
            "banner_index": "INTEGER",
            "host_name": "TEXT",
            "reminder_sent": "INTEGER NOT NULL DEFAULT 0",
            "start_dm_sent": "INTEGER NOT NULL DEFAULT 0",
            "event_id": "TEXT",
            "checkin_day_sent": "INTEGER NOT NULL DEFAULT 0",
            "checkin_hours_sent": "INTEGER NOT NULL DEFAULT 0",
        })
        await db.execute("""
            CREATE TABLE IF NOT EXISTS session_players (
                session_id INTEGER NOT NULL,
                user_id    TEXT    NOT NULL,
                joined_at  TEXT    NOT NULL,
                team_position INTEGER,
                hidden     INTEGER NOT NULL DEFAULT 0,
                confirmed  INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (session_id, user_id)
            )
        """)
        await _add_missing_columns(db, "session_players", {
            "team_position": "INTEGER",
            "hidden": "INTEGER NOT NULL DEFAULT 0",
            "confirmed": "INTEGER NOT NULL DEFAULT 0",
        })
        await db.execute("""
            CREATE TABLE IF NOT EXISTS session_waitlist (
                session_id    INTEGER NOT NULL,
                user_id       TEXT    NOT NULL,
                team_position INTEGER,
                joined_at     TEXT    NOT NULL,
                PRIMARY KEY (session_id, user_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS session_cohosts (
                session_id INTEGER NOT NULL,
                user_id    TEXT    NOT NULL,
                PRIMARY KEY (session_id, user_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS session_feedback (
                session_id INTEGER NOT NULL,
                user_id    TEXT    NOT NULL,
                rating     INTEGER NOT NULL,
                comment    TEXT,
                updated_at TEXT    NOT NULL,
                PRIMARY KEY (session_id, user_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS user_timezones (
                user_id  TEXT PRIMARY KEY,
                timezone TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS session_teams (
                session_id INTEGER NOT NULL,
                position   INTEGER NOT NULL,
                name       TEXT    NOT NULL,
                slots      INTEGER NOT NULL,
                PRIMARY KEY (session_id, position)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS host_roles (
                guild_id TEXT PRIMARY KEY,
                role_id  TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS admin_roles (
                guild_id TEXT PRIMARY KEY,
                role_id  TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS bot_state (
                key   TEXT PRIMARY KEY,
                value INTEGER NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
                thread_id TEXT PRIMARY KEY,
                number    INTEGER NOT NULL,
                label     TEXT NOT NULL,
                user_id   TEXT NOT NULL,
                closed_at TEXT
            )
        """)
        await _add_missing_columns(db, "tickets", {"closed_at": "TEXT"})
        await db.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _add_missing_columns(db: aiosqlite.Connection, table: str, columns: dict[str, str]) -> None:
    """Adds any column in `columns` (name -> SQL type) missing from an already-existing table."""
    async with db.execute(f"PRAGMA table_info({table})") as cur:
        existing = {row[1] async for row in cur}
    for name, sql_type in columns.items():
        if name not in existing:
            await db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}")


# --- Host roles ---

async def set_host_role(guild_id: int, role_id: int) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "INSERT INTO host_roles (guild_id, role_id) VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET role_id = excluded.role_id",
            (str(guild_id), str(role_id)),
        )
        await db.commit()


async def get_host_role(guild_id: int) -> int | None:
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT role_id FROM host_roles WHERE guild_id = ?", (str(guild_id),)
        ) as cur:
            row = await cur.fetchone()
    return int(row[0]) if row else None


async def set_admin_role(guild_id: int, role_id: int) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "INSERT INTO admin_roles (guild_id, role_id) VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET role_id = excluded.role_id",
            (str(guild_id), str(role_id)),
        )
        await db.commit()


async def clear_admin_role(guild_id: int) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute("DELETE FROM admin_roles WHERE guild_id = ?", (str(guild_id),))
        await db.commit()


async def get_admin_role(guild_id: int) -> int | None:
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT role_id FROM admin_roles WHERE guild_id = ?", (str(guild_id),)
        ) as cur:
            row = await cur.fetchone()
    return int(row[0]) if row else None


# --- Sessions ---

async def create_session(
    guild_id: int,
    channel_id: int,
    host_id: int,
    company_name: str,
    max_players: int,
    start_time_utc: datetime,
    description: str | None = None,
    logo_url: str | None = None,
    server_name: str | None = None,
    host_name: str | None = None,
    server_code: str | None = None,
) -> int:
    """Returns the new session's id (a random 9-digit number, not sequential)."""
    async with aiosqlite.connect(_db_path) as db:
        while True:
            session_id = random.randint(MIN_SESSION_ID, MAX_SESSION_ID)
            try:
                await db.execute(
                    "INSERT INTO sessions "
                    "(id, guild_id, channel_id, host_id, host_name, company_name, max_players, start_time_utc, "
                    "description, logo_url, server_name, server_code) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        session_id,
                        str(guild_id),
                        str(channel_id),
                        str(host_id),
                        host_name,
                        company_name,
                        max_players,
                        start_time_utc.isoformat(),
                        description,
                        logo_url,
                        server_name,
                        server_code,
                    ),
                )
            except aiosqlite.IntegrityError:
                continue
            await db.commit()
            return session_id


async def set_session_message(session_id: int, message_id: int) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "UPDATE sessions SET message_id = ? WHERE id = ?", (str(message_id), session_id)
        )
        await db.commit()


async def set_session_thread(session_id: int, thread_id: int) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "UPDATE sessions SET thread_id = ? WHERE id = ?", (str(thread_id), session_id)
        )
        await db.commit()


async def set_session_banner_index(session_id: int, banner_index: int) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "UPDATE sessions SET banner_index = ? WHERE id = ?",
            (banner_index, session_id),
        )
        await db.commit()


async def get_next_ticket_number(prefix: str) -> int:
    key = f"ticket:{prefix.lower()}"
    async with aiosqlite.connect(_db_path) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute("SELECT value FROM bot_state WHERE key = ?", (key,)) as cur:
            row = await cur.fetchone()
        number = (int(row[0]) if row else 0) + 1
        await db.execute(
            "INSERT INTO bot_state (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, number),
        )
        await db.commit()
    return number


async def add_ticket(thread_id: int, number: int, label: str, user_id: int) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "INSERT OR REPLACE INTO tickets (thread_id, number, label, user_id) VALUES (?, ?, ?, ?)",
            (str(thread_id), number, label, str(user_id)),
        )
        await db.commit()


async def get_ticket(thread_id: int) -> dict | None:
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT number, label, user_id, closed_at FROM tickets WHERE thread_id = ?",
            (str(thread_id),),
        ) as cur:
            row = await cur.fetchone()
    if not row:
        return None
    return {"number": row[0], "label": row[1], "user_id": int(row[2]), "closed_at": row[3]}


async def mark_ticket_closed(thread_id: int) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "UPDATE tickets SET closed_at = ? WHERE thread_id = ?", (_now(), str(thread_id))
        )
        await db.commit()


async def get_expired_closed_tickets(hours: int) -> list[int]:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT thread_id FROM tickets WHERE closed_at IS NOT NULL AND closed_at <= ?",
            (cutoff,),
        ) as cur:
            return [int(row[0]) async for row in cur]


async def remove_ticket(thread_id: int) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute("DELETE FROM tickets WHERE thread_id = ?", (str(thread_id),))
        await db.commit()


async def get_next_banner_index(image_count: int) -> int:
    if image_count <= 0:
        return 0
    async with aiosqlite.connect(_db_path) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT value FROM bot_state WHERE key = 'banner_index'"
        ) as cur:
            row = await cur.fetchone()
        index = int(row[0]) if row else 0
        await db.execute(
            "INSERT INTO bot_state (key, value) VALUES ('banner_index', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            ((index + 1) % image_count,),
        )
        await db.commit()
    return index % image_count


async def get_session(session_id: int) -> dict | None:
    async with aiosqlite.connect(_db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_session_by_thread_id(thread_id: int) -> dict | None:
    async with aiosqlite.connect(_db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM sessions WHERE thread_id = ?", (str(thread_id),)
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_pending_sessions() -> list[dict]:
    async with aiosqlite.connect(_db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM sessions WHERE status = 'pending'") as cur:
            rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_pending_sessions_for_guild(guild_id: int) -> list[dict]:
    async with aiosqlite.connect(_db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM sessions WHERE status = 'pending' AND guild_id = ? "
            "ORDER BY start_time_utc ASC",
            (str(guild_id),),
        ) as cur:
            rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_active_sessions_for_guild(guild_id: int) -> list[dict]:
    async with aiosqlite.connect(_db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM sessions WHERE status = 'fired' AND guild_id = ? "
            "ORDER BY start_time_utc ASC",
            (str(guild_id),),
        ) as cur:
            rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def get_due_sessions() -> list[dict]:
    now = datetime.now(timezone.utc).isoformat()
    async with aiosqlite.connect(_db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM sessions WHERE status = 'pending' AND start_time_utc <= ?", (now,)
        ) as cur:
            rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def set_session_status(session_id: int, status: str) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute("UPDATE sessions SET status = ? WHERE id = ?", (status, session_id))
        await db.commit()


async def mark_session_reminder_sent(session_id: int) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "UPDATE sessions SET reminder_sent = 1 WHERE id = ?", (session_id,)
        )
        await db.commit()


async def mark_session_start_dm_sent(session_id: int) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "UPDATE sessions SET start_dm_sent = 1 WHERE id = ?", (session_id,)
        )
        await db.commit()


async def update_session_max_players(session_id: int, max_players: int) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "UPDATE sessions SET max_players = ? WHERE id = ?", (max_players, session_id)
        )
        await db.commit()


async def update_session_start_time(session_id: int, start_time_utc: datetime) -> None:
    """Moves a session and re-arms its reminder, start DM and check-ins for the new time."""
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "UPDATE sessions SET start_time_utc = ?, reminder_sent = 0, start_dm_sent = 0, "
            "checkin_day_sent = 0, checkin_hours_sent = 0 WHERE id = ?",
            (start_time_utc.isoformat(), session_id),
        )
        await db.execute("UPDATE session_players SET confirmed = 0 WHERE session_id = ?", (session_id,))
        await db.commit()


async def update_session_details(
    session_id: int, company_name: str, description: str, host_name: str | None
) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "UPDATE sessions SET company_name = ?, description = ?, host_name = ? WHERE id = ?",
            (company_name, description, host_name, session_id),
        )
        await db.commit()


async def set_session_event(session_id: int, event_id: int | None) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "UPDATE sessions SET event_id = ? WHERE id = ?",
            (str(event_id) if event_id else None, session_id),
        )
        await db.commit()


async def mark_checkin_sent(session_id: int, which: str) -> None:
    """which: 'day' or 'hours'. Sending the 5-hour check-in also closes the 24-hour one."""
    columns = "checkin_day_sent = 1, checkin_hours_sent = 1" if which == "hours" else "checkin_day_sent = 1"
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(f"UPDATE sessions SET {columns} WHERE id = ?", (session_id,))
        await db.commit()


async def update_session_server_name(session_id: int, server_name: str | None) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "UPDATE sessions SET server_name = ? WHERE id = ?", (server_name, session_id)
        )
        await db.commit()


async def update_session_server_code(session_id: int, server_code: str | None) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "UPDATE sessions SET server_code = ? WHERE id = ?", (server_code, session_id)
        )
        await db.commit()


# --- Session players ---

async def add_player(session_id: int, user_id: int, hidden: bool = False) -> bool:
    """Returns False if the user already joined. Hidden players don't count toward the limit or roster."""
    async with aiosqlite.connect(_db_path) as db:
        try:
            await db.execute(
                "INSERT INTO session_players (session_id, user_id, joined_at, hidden) VALUES (?, ?, ?, ?)",
                (session_id, str(user_id), _now(), int(hidden)),
            )
        except aiosqlite.IntegrityError:
            return False
        await db.commit()
    return True


async def remove_player(session_id: int, user_id: int) -> bool:
    """Returns False if the user hadn't joined."""
    async with aiosqlite.connect(_db_path) as db:
        cur = await db.execute(
            "DELETE FROM session_players WHERE session_id = ? AND user_id = ?",
            (session_id, str(user_id)),
        )
        await db.commit()
    return cur.rowcount > 0


async def get_players(session_id: int) -> list[int]:
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT user_id FROM session_players WHERE session_id = ? ORDER BY joined_at",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
    return [int(r[0]) for r in rows]


async def get_player_teams(session_id: int) -> dict[int, int | None]:
    """Maps each joined user id to their team position (None when the player has no team)."""
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT user_id, team_position FROM session_players "
            "WHERE session_id = ? AND hidden = 0 ORDER BY joined_at",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
    return {int(r[0]): r[1] for r in rows}


async def set_player_confirmed(session_id: int, user_id: int) -> bool:
    """Marks a player as coming. Returns False if they aren't in the session."""
    async with aiosqlite.connect(_db_path) as db:
        cur = await db.execute(
            "UPDATE session_players SET confirmed = 1 WHERE session_id = ? AND user_id = ?",
            (session_id, str(user_id)),
        )
        await db.commit()
    return cur.rowcount > 0


async def get_checkin_status(session_id: int) -> dict[int, bool]:
    """Maps each visible player to whether they confirmed they're coming."""
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT user_id, confirmed FROM session_players "
            "WHERE session_id = ? AND hidden = 0 ORDER BY joined_at",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
    return {int(r[0]): bool(r[1]) for r in rows}


async def get_hidden_players(session_id: int) -> list[int]:
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT user_id FROM session_players WHERE session_id = ? AND hidden = 1 ORDER BY joined_at",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
    return [int(r[0]) for r in rows]


# --- Session teams ---

async def set_session_teams(session_id: int, teams: list[tuple[str, int]]) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute("DELETE FROM session_teams WHERE session_id = ?", (session_id,))
        await db.executemany(
            "INSERT INTO session_teams (session_id, position, name, slots) VALUES (?, ?, ?, ?)",
            [(session_id, position, name, slots) for position, (name, slots) in enumerate(teams)],
        )
        await db.commit()


async def get_session_teams(session_id: int) -> list[dict]:
    async with aiosqlite.connect(_db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT position, name, slots FROM session_teams WHERE session_id = ? ORDER BY position",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def join_team(session_id: int, user_id: int, position: int) -> str:
    """Puts the user on a team, checking the slot count in the same transaction.

    Returns 'joined', 'switched', 'same', 'full' or 'missing' (no such team).
    """
    async with aiosqlite.connect(_db_path) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT slots FROM session_teams WHERE session_id = ? AND position = ?",
            (session_id, position),
        ) as cur:
            team = await cur.fetchone()
        if team is None:
            await db.rollback()
            return "missing"
        async with db.execute(
            "SELECT team_position FROM session_players WHERE session_id = ? AND user_id = ?",
            (session_id, str(user_id)),
        ) as cur:
            existing = await cur.fetchone()
        if existing is not None and existing[0] == position:
            await db.rollback()
            return "same"
        async with db.execute(
            "SELECT COUNT(*) FROM session_players WHERE session_id = ? AND team_position = ?",
            (session_id, position),
        ) as cur:
            taken = (await cur.fetchone())[0]
        if taken >= team[0]:
            await db.rollback()
            return "full"
        if existing is None:
            await db.execute(
                "INSERT INTO session_players (session_id, user_id, joined_at, team_position) VALUES (?, ?, ?, ?)",
                (session_id, str(user_id), _now(), position),
            )
        else:
            await db.execute(
                "UPDATE session_players SET team_position = ? WHERE session_id = ? AND user_id = ?",
                (position, session_id, str(user_id)),
            )
        await db.commit()
    return "joined" if existing is None else "switched"


async def count_team_players(session_id: int) -> dict[int, int]:
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT team_position, COUNT(*) FROM session_players "
            "WHERE session_id = ? AND team_position IS NOT NULL GROUP BY team_position",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
    return {r[0]: r[1] for r in rows}


async def remove_waitlist_for_missing_teams(session_id: int, team_count: int) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "DELETE FROM session_waitlist WHERE session_id = ? AND team_position >= ?",
            (session_id, team_count),
        )
        await db.commit()


# --- Waitlist ---

async def add_to_waitlist(session_id: int, user_id: int, team_position: int | None = None) -> bool:
    """Returns False if the user is already on this session's waitlist."""
    async with aiosqlite.connect(_db_path) as db:
        try:
            await db.execute(
                "INSERT INTO session_waitlist (session_id, user_id, team_position, joined_at) VALUES (?, ?, ?, ?)",
                (session_id, str(user_id), team_position, _now()),
            )
        except aiosqlite.IntegrityError:
            return False
        await db.commit()
    return True


async def remove_from_waitlist(session_id: int, user_id: int) -> bool:
    async with aiosqlite.connect(_db_path) as db:
        cur = await db.execute(
            "DELETE FROM session_waitlist WHERE session_id = ? AND user_id = ?",
            (session_id, str(user_id)),
        )
        await db.commit()
    return cur.rowcount > 0


async def get_waitlist(session_id: int) -> list[dict]:
    """Waitlisted users in order: [{'user_id': int, 'team_position': int | None}]."""
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT user_id, team_position FROM session_waitlist WHERE session_id = ? ORDER BY joined_at",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
    return [{"user_id": int(r[0]), "team_position": r[1]} for r in rows]


async def promote_from_waitlist(session_id: int) -> list[dict]:
    """Moves waitlisted users into open spots, first come first served, in one transaction.

    Returns the promoted entries ({'user_id', 'team_position'}). With teams, a user only fills a
    spot on the team they waited for, so a later user can move up for a different team.
    """
    async with aiosqlite.connect(_db_path) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute("SELECT max_players FROM sessions WHERE id = ?", (session_id,)) as cur:
            row = await cur.fetchone()
        if row is None:
            await db.rollback()
            return []
        max_players = row[0]
        async with db.execute(
            "SELECT position, slots FROM session_teams WHERE session_id = ?", (session_id,)
        ) as cur:
            slots = {r[0]: r[1] async for r in cur}
        async with db.execute(
            "SELECT team_position, COUNT(*) FROM session_players "
            "WHERE session_id = ? AND hidden = 0 GROUP BY team_position",
            (session_id,),
        ) as cur:
            taken = {r[0]: r[1] async for r in cur}
        total = sum(taken.values())
        async with db.execute(
            "SELECT user_id, team_position FROM session_waitlist WHERE session_id = ? ORDER BY joined_at",
            (session_id,),
        ) as cur:
            waiting = await cur.fetchall()
        async with db.execute(
            "SELECT user_id FROM session_players WHERE session_id = ?", (session_id,)
        ) as cur:
            already_in = {r[0] async for r in cur}

        promoted = []
        for user_id, position in waiting:
            if user_id in already_in:
                await db.execute(
                    "DELETE FROM session_waitlist WHERE session_id = ? AND user_id = ?", (session_id, user_id)
                )
                continue
            if slots:
                if position not in slots or taken.get(position, 0) >= slots[position]:
                    continue
                taken[position] = taken.get(position, 0) + 1
            elif total >= max_players:
                break
            total += 1
            await db.execute(
                "INSERT INTO session_players (session_id, user_id, joined_at, team_position) VALUES (?, ?, ?, ?)",
                (session_id, user_id, _now(), position if slots else None),
            )
            await db.execute(
                "DELETE FROM session_waitlist WHERE session_id = ? AND user_id = ?", (session_id, user_id)
            )
            promoted.append({"user_id": int(user_id), "team_position": position if slots else None})
        await db.commit()
    return promoted


# --- Co-hosts ---

async def add_cohost(session_id: int, user_id: int) -> bool:
    async with aiosqlite.connect(_db_path) as db:
        try:
            await db.execute(
                "INSERT INTO session_cohosts (session_id, user_id) VALUES (?, ?)", (session_id, str(user_id))
            )
        except aiosqlite.IntegrityError:
            return False
        await db.commit()
    return True


async def remove_cohost(session_id: int, user_id: int) -> bool:
    async with aiosqlite.connect(_db_path) as db:
        cur = await db.execute(
            "DELETE FROM session_cohosts WHERE session_id = ? AND user_id = ?", (session_id, str(user_id))
        )
        await db.commit()
    return cur.rowcount > 0


async def get_cohosts(session_id: int) -> list[int]:
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT user_id FROM session_cohosts WHERE session_id = ?", (session_id,)
        ) as cur:
            return [int(r[0]) async for r in cur]


# --- Feedback ---

async def set_feedback_rating(session_id: int, user_id: int, rating: int) -> None:
    """Saves or changes a player's 1-5 rating, keeping any comment they already wrote."""
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "INSERT INTO session_feedback (session_id, user_id, rating, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(session_id, user_id) DO UPDATE SET rating = excluded.rating, updated_at = excluded.updated_at",
            (session_id, str(user_id), rating, _now()),
        )
        await db.commit()


async def set_feedback_comment(session_id: int, user_id: int, comment: str | None) -> bool:
    """Returns False if the player hasn't rated the session yet."""
    async with aiosqlite.connect(_db_path) as db:
        cur = await db.execute(
            "UPDATE session_feedback SET comment = ?, updated_at = ? WHERE session_id = ? AND user_id = ?",
            (comment, _now(), session_id, str(user_id)),
        )
        await db.commit()
    return cur.rowcount > 0


async def get_feedback_entry(session_id: int, user_id: int) -> dict | None:
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT rating, comment FROM session_feedback WHERE session_id = ? AND user_id = ?",
            (session_id, str(user_id)),
        ) as cur:
            row = await cur.fetchone()
    return {"rating": row[0], "comment": row[1]} if row else None


async def get_feedback(session_id: int) -> list[dict]:
    """All ratings for a session, oldest first: [{'rating': int, 'comment': str | None}]."""
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT rating, comment FROM session_feedback WHERE session_id = ? ORDER BY updated_at",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
    return [{"rating": r[0], "comment": r[1]} for r in rows]


# --- User timezones ---

async def set_user_timezone(user_id: int, zone_name: str) -> None:
    async with aiosqlite.connect(_db_path) as db:
        await db.execute(
            "INSERT INTO user_timezones (user_id, timezone) VALUES (?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET timezone = excluded.timezone",
            (str(user_id), zone_name),
        )
        await db.commit()


async def get_user_timezone(user_id: int) -> str | None:
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT timezone FROM user_timezones WHERE user_id = ?", (str(user_id),)
        ) as cur:
            row = await cur.fetchone()
    return row[0] if row else None


async def count_players(session_id: int) -> int:
    async with aiosqlite.connect(_db_path) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM session_players WHERE session_id = ? AND hidden = 0", (session_id,)
        ) as cur:
            row = await cur.fetchone()
    return row[0]
