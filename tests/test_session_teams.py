import asyncio
from types import SimpleNamespace

import pytest

import database
import session_logic
from cogs.sessions import (
    SessionSetupView,
    TeamPickerView,
    build_player_list,
    build_session_sections,
)


def test_parse_teams_accepts_both_orders_and_separators():
    assert session_logic.parse_teams("Bus Driver: 20\nPolice: 5, EMS:5") == [
        ("Bus Driver", 20), ("Police", 5), ("EMS", 5),
    ]
    assert session_logic.parse_teams("20 bus drivers, 5 police officers") == [
        ("bus drivers", 20), ("police officers", 5),
    ]
    assert session_logic.parse_teams("  ") == []


@pytest.mark.parametrize("text", ["Police", "Police: 0", "Police: 5, police: 3", "Police: lots"])
def test_parse_teams_rejects_bad_input(text):
    with pytest.raises(ValueError):
        session_logic.parse_teams(text)


def test_parse_session_datetime():
    assert session_logic.parse_session_datetime("2099-01-02", "18:30").hour == 18
    with pytest.raises(ValueError):
        session_logic.parse_session_datetime("02/01/2099", "18:30")


def test_player_list_without_teams_is_one_comma_line():
    assert build_player_list([1, 2]) == "<@1>, <@2>"
    assert build_player_list([]) == "*No players joined yet*"


def test_player_list_groups_by_team():
    teams = [
        {"position": 0, "name": "Bus Driver", "slots": 20},
        {"position": 1, "name": "Police", "slots": 5},
    ]
    text = build_player_list([1, 2, 3], teams, {1: 0, 2: 1, 3: 0})
    assert text.splitlines() == [
        "**Bus Driver** (2/20)", "<@1>, <@3>",
        "**Police** (1/5)", "<@2>",
    ]
    assert "-# Open" in build_player_list([], teams, {})


def test_session_header_shows_host():
    session = {
        "company_name": "FCCSD", "host_name": "Jayxqy", "status": "pending",
        "start_time_utc": "2099-01-01T00:00:00+00:00", "max_players": 30,
    }
    header, _, _, players = build_session_sections(session, [])
    assert header == "# FCCSD\n-# Hosted by Jayxqy"
    assert players.startswith("Players (0/30)")


def test_join_team_respects_slots_and_switches(tmp_path):
    database.set_path(str(tmp_path / "teams.db"))

    async def run():
        await database.init_db()
        await database.set_session_teams(1, [("Police", 1), ("EMS", 2)])
        assert await database.join_team(1, 100, 0) == "joined"
        assert await database.join_team(1, 200, 0) == "full"
        assert await database.join_team(1, 100, 0) == "same"
        assert await database.join_team(1, 100, 1) == "switched"
        assert await database.join_team(1, 200, 0) == "joined"
        assert await database.join_team(1, 200, 9) == "missing"
        assert await database.get_player_teams(1) == {100: 1, 200: 0}
        assert await database.remove_player(1, 100)
        assert await database.get_players(1) == [200]

    asyncio.run(run())


def test_team_picker_hides_full_and_current_teams():
    async def run():
        teams = [
            {"position": 0, "name": "Police", "slots": 1},
            {"position": 1, "name": "EMS", "slots": 5},
            {"position": 2, "name": "Bus Driver", "slots": 5},
        ]
        picker = TeamPickerView(1, teams, {7: 0, 8: 1}, user_id=8)
        assert [o.label for o in picker.select.options] == ["Bus Driver"]
        assert "You're on **EMS**" in picker.status.content
        assert "Full: Police" in picker.status.content
        newcomer = TeamPickerView(1, teams[:1], {7: 0}, user_id=9)
        assert [(o.label, o.value) for o in newcomer.select.options] == [("Police (waitlist)", "w0")]

    asyncio.run(run())


def test_setup_panel_enables_post_once_required_parts_are_filled():
    async def run():
        from datetime import datetime, timedelta, timezone

        panel = SessionSetupView(cog=None, host=SimpleNamespace(id=1, name="host", display_name="Host"))

        def post_button():
            return next(b for b in panel.walk_children() if getattr(b, "label", None) == "Post Session")

        assert post_button().disabled
        draft = panel.draft
        draft.company_name, draft.description = "FCCSD", "Christmas event"
        draft.start_dt = datetime.now(timezone.utc) + timedelta(days=1)
        draft.teams = [("Bus Driver", 20), ("Police", 5), ("EMS", 5)]
        panel.render()
        assert draft.total_players == 30
        assert not post_button().disabled

    asyncio.run(run())
