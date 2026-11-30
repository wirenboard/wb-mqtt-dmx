import pytest

from wb.mqtt_dmx import main


@pytest.mark.parametrize(
    "pattern, second, frame",
    [
        ("blink", 0, bytes([255, 255, 255])),
        ("blink", 1, bytes([0, 0, 0])),
        ("full", 5, bytes([255, 255, 255])),
        ("ramp", 0, bytes([1, 2, 3])),
    ],
)
def test_test_port_patterns(pattern: str, second: int, frame: bytes) -> None:
    assert main.pattern_frame(pattern, 3, second) == frame


def test_unknown_pattern_is_an_error() -> None:
    with pytest.raises(ValueError, match="unknown pattern"):
        main.pattern_frame("disco", 3, 0)
