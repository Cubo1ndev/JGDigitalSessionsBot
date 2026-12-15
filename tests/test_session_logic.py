from datetime import datetime, timezone

import pytest

import session_logic


def test_build_session_datetime_accepts_valid_future_date():
    dt = session_logic.build_session_datetime(year=2099, month=1, day=1, hour=20, minute=0)
    assert dt == datetime(2099, 1, 1, 20, 0, tzinfo=timezone.utc)


def test_build_session_datetime_rejects_invalid_calendar_date():
    with pytest.raises(ValueError):
        session_logic.build_session_datetime(year=2099, month=2, day=30, hour=20, minute=0)


def test_build_session_datetime_rejects_past_date():
    with pytest.raises(ValueError):
        session_logic.build_session_datetime(year=2000, month=1, day=1, hour=20, minute=0)


def test_validate_max_players_accepts_positive_int():
    assert session_logic.validate_max_players(10) == 10


def test_validate_max_players_rejects_zero_or_negative():
    with pytest.raises(ValueError):
        session_logic.validate_max_players(0)
    with pytest.raises(ValueError):
        session_logic.validate_max_players(-5)


def test_validate_max_players_rejects_below_current_count():
    with pytest.raises(ValueError):
        session_logic.validate_max_players(4, current_count=5)
    assert session_logic.validate_max_players(5, current_count=5) == 5
    assert session_logic.validate_max_players(6, current_count=5) == 6


def test_has_room_true_when_below_capacity():
    assert session_logic.has_room(current_count=3, max_players=5) is True


def test_has_room_false_when_at_capacity():
    assert session_logic.has_room(current_count=5, max_players=5) is False


def test_has_host_permission_administrator_always_allowed():
    assert session_logic.has_host_permission(
        is_administrator=True, member_role_ids=set(), host_role_id=None
    ) is True


def test_has_host_permission_matching_role_allowed():
    assert session_logic.has_host_permission(
        is_administrator=False, member_role_ids={1, 2, 3}, host_role_id=2
    ) is True


def test_has_host_permission_no_host_role_configured_denied():
    assert session_logic.has_host_permission(
        is_administrator=False, member_role_ids={1, 2, 3}, host_role_id=None
    ) is False


def test_has_host_permission_missing_role_denied():
    assert session_logic.has_host_permission(
        is_administrator=False, member_role_ids={1, 3}, host_role_id=2
    ) is False


def test_can_manage_session_allowed_for_original_host():
    assert session_logic.can_manage_session(is_administrator=False, is_original_host=True) is True


def test_can_manage_session_allowed_for_administrator():
    assert session_logic.can_manage_session(is_administrator=True, is_original_host=False) is True


def test_can_manage_session_denied_for_neither():
    assert session_logic.can_manage_session(is_administrator=False, is_original_host=False) is False


def test_is_session_host_only_matches_the_original_host():
    assert session_logic.is_session_host(user_id=7, host_id=7) is True
    assert session_logic.is_session_host(user_id=8, host_id=7) is False


def test_is_image_attachment_true_for_image_content_type():
    assert session_logic.is_image_attachment("image/png") is True


def test_is_image_attachment_false_for_non_image_content_type():
    assert session_logic.is_image_attachment("text/plain") is False


def test_is_image_attachment_false_for_none():
    assert session_logic.is_image_attachment(None) is False


def test_normalize_server_code_strips_hash_and_spaces():
    assert session_logic.normalize_server_code("  #3E5CB662 ") == "3E5CB662"
    assert session_logic.normalize_server_code("") == ""


@pytest.mark.parametrize("bad", ["3E5:CB662", "3E5|CB662", "3E5 CB662", "x" * 51])
def test_normalize_server_code_rejects_what_launch_data_cannot_carry(bad):
    with pytest.raises(ValueError):
        session_logic.normalize_server_code(bad)


def test_build_join_url_passes_server_as_launch_data():
    assert session_logic.build_join_url("3E5CB662") == (
        "https://www.roblox.com/games/start?placeId=4898233867&launchData=s%3A3E5CB662"
    )


def test_parse_session_datetime_converts_local_time_to_utc():
    zone = session_logic.resolve_timezone("europe/amsterdam")
    summer = session_logic.parse_session_datetime("2099-07-01", "18:30", zone)
    winter = session_logic.parse_session_datetime("2099-01-01", "18:30", zone)
    assert (summer.hour, summer.minute, summer.tzinfo) == (16, 30, timezone.utc)
    assert (winter.hour, winter.minute) == (17, 30)


def test_resolve_timezone_rejects_unknown_names():
    with pytest.raises(ValueError):
        session_logic.resolve_timezone("Mars/Olympus_Mons")


def test_search_timezones_puts_prefix_matches_first():
    assert session_logic.search_timezones("amster")[0] == "Europe/Amsterdam"
    assert "America/New_York" in session_logic.search_timezones("new york")


def test_checkin_due_sends_day_then_hours_once_each():
    hour = 3600
    assert session_logic.checkin_due(30 * hour, False, False) is None
    assert session_logic.checkin_due(20 * hour, False, False) == "day"
    assert session_logic.checkin_due(20 * hour, True, False) is None
    assert session_logic.checkin_due(4 * hour, True, False) == "hours"
    assert session_logic.checkin_due(4 * hour, True, True) is None
    assert session_logic.checkin_due(0, False, False) is None


def test_checkin_due_skips_day_checkin_inside_five_hours():
    assert session_logic.checkin_due(2 * 3600, False, False) == "hours"


def test_validate_team_edit_allows_rename_and_growth():
    teams = [{"position": 0, "name": "Bus", "slots": 5}, {"position": 1, "name": "Police", "slots": 2}]
    session_logic.validate_team_edit(teams, {0: 3}, [("Bus Drivers", 6)])


def test_validate_team_edit_blocks_shrinking_below_members_or_dropping_full_team():
    teams = [{"position": 0, "name": "Bus", "slots": 5}, {"position": 1, "name": "Police", "slots": 2}]
    with pytest.raises(ValueError):
        session_logic.validate_team_edit(teams, {0: 3}, [("Bus", 2), ("Police", 2)])
    with pytest.raises(ValueError):
        session_logic.validate_team_edit(teams, {1: 1}, [("Bus", 5)])


def test_can_manage_session_allowed_for_cohost():
    assert session_logic.can_manage_session(is_administrator=False, is_original_host=False, is_cohost=True) is True
    assert session_logic.can_manage_session(is_administrator=False, is_original_host=False) is False


def test_summarize_feedback_averages_and_counts_stars():
    average, counts = session_logic.summarize_feedback([{"rating": 5}, {"rating": 4}, {"rating": 5}])
    assert round(average, 2) == 4.67
    assert counts == {1: 0, 2: 0, 3: 0, 4: 1, 5: 2}
    assert session_logic.summarize_feedback([]) == (None, {1: 0, 2: 0, 3: 0, 4: 0, 5: 0})
