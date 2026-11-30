import pytest

from wb.mqtt_dmx import main

from .fakes import FakeOps, fake_port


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


def test_test_port_ends_with_an_error_when_the_port_does_not_open(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(main, "DmxPort", lambda path, **kw: fake_port(FakeOps(fail_open=True), path, **kw))
    monkeypatch.setattr(main.signal, "signal", lambda *_: None)  # the test keeps its own Ctrl-C

    assert main.main(["wb-mqtt-dmx", "test-port", "/dev/nope", "--seconds", "1"]) == main.EXIT_FAILURE
    assert "No such file" in capsys.readouterr().err
