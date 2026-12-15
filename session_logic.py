import re
from urllib.parse import quote
from datetime import datetime, timezone


def build_session_datetime(year: int, month: int, day: int, hour: int, minute: int) -> datetime:
    """Builds a UTC datetime from components. Raises ValueError if invalid or not in the future."""
    try:
        dt = datetime(year, month, day, hour, minute, tzinfo=timezone.utc)
    except ValueError:
        raise ValueError("That date/time doesn't exist. Check the year, month, day, hour, and minute.")
    if dt <= datetime.now(timezone.utc):
        raise ValueError("Date/time must be in the future.")
    return dt


def validate_max_players(value: int, current_count: int = 0) -> int:
    """Raises ValueError if value isn't a positive number of players or is lower than current_count."""
    if value <= 0:
        raise ValueError("Max players must be greater than 0.")
    if value < current_count:
        raise ValueError(
            f"Cannot set player limit to {value} because {current_count} player(s) have already joined."
        )
    return value


def has_room(current_count: int, max_players: int) -> bool:
    return current_count < max_players


def has_host_permission(
    is_administrator: bool, member_role_ids: set[int], host_role_id: int | None
) -> bool:
    if is_administrator:
        return True
    if host_role_id is None:
        return False
    return host_role_id in member_role_ids


def can_manage_session(is_administrator: bool, is_original_host: bool) -> bool:
    return is_administrator or is_original_host


def is_session_host(user_id: int, host_id: int) -> bool:
    return user_id == host_id


def is_image_attachment(content_type: str | None) -> bool:
    return bool(content_type) and content_type.startswith("image/")


MAX_TEAMS = 10
MAX_TEAM_NAME_LENGTH = 40
MAX_TEAM_SLOTS = 500


def parse_session_datetime(date_text: str, time_text: str) -> datetime:
    """Parses 'YYYY-MM-DD' and 'HH:MM' (24-hour, UTC). Raises ValueError with a friendly message."""
    try:
        year, month, day = (int(part) for part in date_text.strip().split("-"))
        hour, minute = (int(part) for part in time_text.strip().split(":"))
    except ValueError:
        raise ValueError("Use the date format YYYY-MM-DD and the time format HH:MM (24-hour, UTC).")
    return build_session_datetime(year, month, day, hour, minute)


def parse_teams(text: str) -> list[tuple[str, int]]:
    """Parses teams such as 'Bus Driver: 20, Police: 5' or '20 Bus Drivers' (comma or line separated).

    Returns a list of (name, slots). An empty text returns an empty list.
    Raises ValueError with a friendly message if anything is invalid.
    """
    entries = [part.strip() for part in text.replace("\n", ",").split(",") if part.strip()]
    teams: list[tuple[str, int]] = []
    seen: set[str] = set()
    for entry in entries:
        if ":" in entry:
            name, _, slots_text = entry.rpartition(":")
        else:
            first, _, rest = entry.partition(" ")
            last_rest, _, last = entry.rpartition(" ")
            if first.isdigit():
                slots_text, name = first, rest
            elif last.isdigit():
                name, slots_text = last_rest, last
            else:
                raise ValueError(f"Couldn't read **{entry}**. Write teams like `Bus Driver: 20`.")
        name = name.strip()
        try:
            slots = int(slots_text.strip())
        except ValueError:
            raise ValueError(f"Couldn't read the number of slots in **{entry}**.")
        if not name:
            raise ValueError(f"**{entry}** is missing a team name.")
        if len(name) > MAX_TEAM_NAME_LENGTH:
            raise ValueError(f"Team names can be at most {MAX_TEAM_NAME_LENGTH} characters.")
        if not 1 <= slots <= MAX_TEAM_SLOTS:
            raise ValueError(f"**{name}** needs between 1 and {MAX_TEAM_SLOTS} slots.")
        if name.lower() in seen:
            raise ValueError(f"**{name}** is listed more than once.")
        seen.add(name.lower())
        teams.append((name, slots))
    if len(teams) > MAX_TEAMS:
        raise ValueError(f"A session can have at most {MAX_TEAMS} teams.")
    return teams


ROBLOX_PLACE_ID = 4898233867
_SERVER_CODE_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,50}")


def normalize_server_code(text: str) -> str:
    """Cleans a pasted in-game server ID ("#3E5CB662" -> "3E5CB662"); "" means none.

    Raises ValueError for anything the game's launch data parser can't carry.
    """
    code = text.strip().removeprefix("#").strip()
    if code and not _SERVER_CODE_PATTERN.fullmatch(code):
        raise ValueError("Server ID can only use letters, numbers, - and _ (up to 50 characters).")
    return code


def build_join_url(server_code: str) -> str:
    """Roblox link that opens the game and queues the player for this server (launch data `s:<id>`)."""
    launch_data = quote(f"s:{server_code}", safe="")
    return f"https://www.roblox.com/games/start?placeId={ROBLOX_PLACE_ID}&launchData={launch_data}"
