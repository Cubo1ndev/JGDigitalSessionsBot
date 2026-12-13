import re

from cogs.ping_guard import ids_from_patterns, pattern_for


def test_pattern_round_trip():
    patterns = [pattern_for(123), pattern_for(456), "something else"]
    assert ids_from_patterns(patterns) == {123, 456}
    assert re.search(pattern_for(123), "hi <@123>!")
    assert re.search(pattern_for(123), "hi <@!123>!")
    assert not re.search(pattern_for(123), "hi <@1234>")
