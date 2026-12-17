"""SPICE number parsing (circuitforge.core.units)."""

import math

import pytest

from circuitforge.core.units import parse_value, format_value


@pytest.mark.parametrize("text, expected", [
    # SPICE scale letters are case-insensitive (review finding 4)
    ("100N", 1e-7), ("100n", 1e-7),
    ("4.7U", 4.7e-6), ("4.7u", 4.7e-6),
    ("10P", 1e-11), ("10p", 1e-11),
    ("1F", 1e-15), ("1f", 1e-15),
    ("2T", 2e12), ("3g", 3e9),
    ("4.7k", 4700.0), ("4.7K", 4700.0),
    ("1MEG", 1e6), ("1Meg", 1e6), ("1meg", 1e6),
    ("1M", 1e-3), ("1m", 1e-3),            # M is milli in SPICE
    ("10MIL", 10 * 25.4e-6), ("1mil", 25.4e-6),
    ("2.2u", 2.2e-6), ("2.2µ", 2.2e-6), ("2.2μ", 2.2e-6),
    # trailing units are ignored
    ("10uF", 10e-6), ("100pF", 100e-12), ("4.7kOhm", 4700.0), ("5V", 5.0),
    ("1MegHz", 1e6), ("10mA", 0.01), ("1A", 1.0), ("2.2µF", 2.2e-6),
    # number forms
    ("5.", 5.0), ("-.5", -0.5), ("+3", 3.0), ("1e3", 1000.0), ("1E-3", 1e-3),
    ("2.5e-6u", 2.5e-12), (" 1.5 k ", 1500.0), ("0", 0.0),
    # R notation (IEC 60062)
    ("4k7", 4700.0), ("2R2", 2.2), ("R47", 0.47), ("1M5", 1.5e6),
    ("4n7", 4.7e-9), ("3p3", 3.3e-12), ("2u2", 2.2e-6), ("0R1", 0.1),
    ("4k7Ω", 4700.0),
])
def test_parse_value(text, expected):
    assert parse_value(text) == pytest.approx(expected, rel=1e-12)


@pytest.mark.parametrize("bad", ["", "   ", "abc", "k", "0x10", "1..2", "1.2.3", "--1"])
def test_parse_value_rejects_garbage(bad):
    with pytest.raises(ValueError):
        parse_value(bad)


def test_parse_value_none_and_numbers():
    with pytest.raises(ValueError):
        parse_value(None)
    assert parse_value(3) == 3.0
    assert parse_value(2.5) == 2.5
    assert isinstance(parse_value(3), float)


def test_format_value_round_trips():
    for x in (4700.0, 1e-7, 2.2e-6, 1e6, 0.5, 33e-12):
        assert parse_value(format_value(x, precision=6)) == pytest.approx(x, rel=1e-6)
    assert format_value(0) == "0"
    assert format_value(1500) == "1.5k"
    assert format_value(1e6) == "1Meg"
