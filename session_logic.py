import re
from urllib.parse import quote
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones


def build_session_datetime(
    year: int, month: int, day: int, hour: int, minute: int, zone: tzinfo = timezone.utc
) -> datetime:
    """Builds a datetime in `zone` and returns it in UTC. Raises ValueError if invalid or not in the future."""
    try:
        local = datetime(year, month, day, hour, minute, tzinfo=zone)
    except ValueError:
        raise ValueError("That date/time doesn't exist. Check the year, month, day, hour, and minute.")
    dt = local.astimezone(timezone.utc)
    if dt <= datetime.now(timezone.utc):
        raise ValueError("Date/time must be in the future.")
    return dt


def resolve_timezone(name: str) -> ZoneInfo:
    """Looks up a timezone such as 'Europe/Amsterdam' (any capitalisation). Raises ValueError if unknown."""
    cleaned = name.strip().replace(" ", "_")
    matches = [zone for zone in available_timezones() if zone.lower() == cleaned.lower()]
    if not matches:
        raise ValueError(
            f"**{name}** isn't a timezone I know. Pick one from the list, like `Europe/Amsterdam` or `America/New_York`."
        )
    try:
        return ZoneInfo(matches[0])
    except ZoneInfoNotFoundError:
        raise ValueError(f"**{name}** isn't a timezone I know.")


def search_timezones(text: str, limit: int = 25) -> list[str]:
    """Timezone names containing `text`, best matches (starting with it) first."""
    needle = text.strip().lower().replace(" ", "_")
    names = sorted(zone for zone in available_timezones() if "/" in zone or zone == "UTC")
    if not needle:
        return names[:limit]
    starts = [zone for zone in names if zone.lower().startswith(needle) or zone.lower().split("/")[-1].startswith(needle)]
    contains = [zone for zone in names if needle in zone.lower() and zone not in starts]
    return (starts + contains)[:limit]


CHECKIN_DAY_BEFORE = timedelta(hours=24)
CHECKIN_HOURS_BEFORE = timedelta(hours=5)


def checkin_due(seconds_until_start: float, day_sent: bool, hours_sent: bool) -> str | None:
    """Which check-in to send now: 'hours' (5 hours before), 'day' (24 hours before) or None.

    A session that is already inside the 5-hour window only gets the 5-hour check-in.
    """
    if seconds_until_start <= 0:
        return None
    if not hours_sent and seconds_until_start <= CHECKIN_HOURS_BEFORE.total_seconds():
        return "hours"
    if not day_sent and not hours_sent and seconds_until_start <= CHECKIN_DAY_BEFORE.total_seconds():
        return "day"
    return None


def validate_team_edit(
    current_teams: list[dict], members_per_position: dict[int, int], new_teams: list[tuple[str, int]]
) -> None:
    """Checks a team edit, where line N of the new list replaces team N. Raises ValueError if it would
    drop a team that has players, or give a team fewer slots than it has players."""
    if not new_teams:
        raise ValueError("A session with teams needs at least one team.")
    for team in current_teams:
        position = team["position"]
        taken = members_per_position.get(position, 0)
        if position >= len(new_teams):
            if taken:
                raise ValueError(
                    f"**{team['name']}** still has {taken} player(s), so it can't be removed. Kick or move them first."
                )
            continue
        name, slots = new_teams[position]
        if slots < taken:
            raise ValueError(f"**{name}** already has {taken} player(s), so it needs at least {taken} slots.")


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


def can_manage_session(is_administrator: bool, is_original_host: bool, is_cohost: bool = False) -> bool:
    return is_administrator or is_original_host or is_cohost


def is_session_host(user_id: int, host_id: int) -> bool:
    return user_id == host_id


def is_image_attachment(content_type: str | None) -> bool:
    return bool(content_type) and content_type.startswith("image/")


MAX_TEAMS = 10
MAX_TEAM_NAME_LENGTH = 40
MAX_TEAM_SLOTS = 500


def parse_session_datetime(date_text: str, time_text: str, zone: tzinfo = timezone.utc) -> datetime:
    """Parses 'YYYY-MM-DD' and 'HH:MM' (24-hour) in `zone`, returned in UTC. Raises ValueError with a friendly message."""
    try:
        year, month, day = (int(part) for part in date_text.strip().split("-"))
        hour, minute = (int(part) for part in time_text.strip().split(":"))
    except ValueError:
        raise ValueError("Use the date format YYYY-MM-DD and the time format HH:MM (24-hour).")
    return build_session_datetime(year, month, day, hour, minute, zone)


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


def summarize_feedback(entries: list[dict]) -> tuple[float | None, dict[int, int]]:
    """Average rating (None when there are no ratings) and how many of each star (1-5) were given."""
    counts = {stars: 0 for stars in range(1, 6)}
    for entry in entries:
        if entry["rating"] in counts:
            counts[entry["rating"]] += 1
    total = sum(counts.values())
    average = sum(stars * count for stars, count in counts.items()) / total if total else None
    return average, counts
