import struct

import pytest

from wb.mqtt_dmx import dmx_port as dp

from .fakes import LINE_9600_8N1, FakeOps, fake_port


def test_open_sets_the_line_to_250000_8n2() -> None:
    ops = FakeOps()
    fake_port(ops).open()

    cflag, ospeed = (
        struct.unpack(dp.TERMIOS2_FMT, ops.termios)[2],
        struct.unpack(dp.TERMIOS2_FMT, ops.termios)[7],
    )
    assert ospeed == 250000
    assert cflag & dp.BOTHER and cflag & dp.CSTOPB and cflag & dp.CS8 == dp.CS8
    assert not cflag & dp.PARENB and not cflag & dp.CRTSCTS


def test_open_takes_the_transmitter_from_the_kernel_and_holds_it() -> None:
    ops = FakeOps()
    fake_port(ops).open()

    assert struct.unpack("I", ops.rs485[:4])[0] & dp.SER_RS485_ENABLED == 0
    assert ("ioctl", dp.TIOCMBIS, struct.pack("i", dp.TIOCM_RTS)) in ops.calls


def test_close_gives_the_port_back_as_it_was() -> None:
    ops = FakeOps()
    port = fake_port(ops)
    port.open()
    port.close()

    assert ("ioctl", dp.TIOCMBIC, struct.pack("i", dp.TIOCM_RTS)) in ops.calls
    assert struct.unpack("I", ops.rs485[:4])[0] & dp.SER_RS485_ENABLED
    assert ops.rs485[12:] == bytes(20), "the kernel rejects junk in the padding"
    assert struct.unpack(dp.TERMIOS2_FMT, ops.termios)[7] == 9600
    assert ops.calls[-1] == ("close",)


def test_open_failure_is_a_port_error() -> None:
    with pytest.raises(dp.DmxPortError, match="No such file"):
        fake_port(FakeOps(fail_open=True), "/dev/nope").open()


def test_port_whose_driver_rounds_the_speed_is_closed_again() -> None:
    ops = FakeOps()
    ops.forced_speed = 230400
    port = fake_port(ops)

    with pytest.raises(dp.DmxPortError, match="driver did not accept 250000 baud .got 230400"):
        port.open()
    assert port.fd is None
    assert ops.calls[-1] == ("close",), "the descriptor is not left open: the sender tries again every 5 s"


def test_close_keeps_the_transmitter_on_until_the_last_frame_has_left() -> None:
    ops = FakeOps()
    port = fake_port(ops)
    port.open()
    port.send_frame(bytes([1, 2, 3]))
    ops.calls.clear()
    ops.busy_polls = 3
    port.close()

    requests = ops.requests()
    assert requests[:5] == [dp.TIOCOUTQ] * 4 + [dp.TIOCSERGETLSR], "the queue is polled until it is empty"
    assert requests.index(dp.TIOCMBIC) > requests.index(dp.TIOCSERGETLSR), "only then RTS goes down"
    assert ops.calls.count(("sleep", dp.DRAIN_POLL_S)) == 3


def test_close_does_not_hang_on_a_port_that_never_empties() -> None:
    ops = FakeOps()
    port = fake_port(ops)
    port.open()
    port.send_frame(bytes([1]))
    ops.busy_polls = 10**9
    port.close()

    assert ("tcdrain",) not in ops.calls
    assert ops.calls[-1] == ("close",)


def test_frames_stop_when_another_program_changes_the_line() -> None:
    ops = FakeOps()
    port = fake_port(ops)
    port.open()
    port.send_frame(bytes([1]))
    ops.termios = LINE_9600_8N1  # wb-mqtt-serial took the port, or let go of it and put its settings back
    ops.calls.clear()

    with pytest.raises(dp.DmxPortError, match="another program changed the line settings .now 9600 baud"):
        port.send_frame(bytes([2]))
    assert ops.written() == [], "nothing goes out at the wrong speed"

    port.close()
    assert ops.termios == LINE_9600_8N1, "the other program keeps its settings"
    assert (
        struct.unpack("I", ops.rs485[:4])[0] & dp.SER_RS485_ENABLED
    ), "and gets the transmitter control back"


def test_frame_is_break_mab_start_code_and_slots() -> None:
    ops = FakeOps()
    port = fake_port(ops, break_us=176, mab_us=20)
    port.open()
    ops.calls.clear()
    port.send_frame(bytes([1, 2, 3]))

    assert ops.calls == [
        ("ioctl", dp.TCGETS2, bytes(44)),
        ("ioctl", dp.TIOCSBRK, b""),
        ("spin_us", 176),
        ("ioctl", dp.TIOCCBRK, b""),
        ("spin_us", 20),
        ("write", b"\x00\x01\x02\x03"),
    ]


def test_next_frame_waits_for_the_previous_one_to_leave_the_uart() -> None:
    ops = FakeOps()
    port = fake_port(ops)
    port.open()
    port.send_frame(bytes([1]))
    ops.calls.clear()
    port.send_frame(bytes([9]))

    assert ops.requests()[:3] == [dp.TCGETS2, dp.TIOCOUTQ, dp.TIOCSERGETLSR]
    assert ops.written() == [b"\x00\x09"]
    assert port.frames == 2


def test_timings_are_clamped_to_the_standard_minimum() -> None:
    port = fake_port(FakeOps(), break_us=10, mab_us=1)

    assert (port.break_us, port.mab_us) == (dp.MIN_BREAK_US, dp.MIN_MAB_US)


@pytest.mark.parametrize("asked, used", [(0, 0), (50, 50), (99999, dp.MAX_SLOT_GAP_US), (-5, 0)])
def test_pause_between_slots_is_clamped(asked: int, used: int) -> None:
    assert fake_port(FakeOps(), slot_gap_us=asked).slot_gap_us == used


def test_with_a_pause_the_frame_goes_out_byte_by_byte() -> None:
    ops = FakeOps()
    port = fake_port(ops, slot_gap_us=50)
    port.open()
    ops.calls.clear()
    port.send_frame(bytes([1, 2]))

    pause = (dp.SLOT_US + 50 - dp.SLEEP_OVERHEAD_US) / 1e6
    assert ops.calls[5:] == [
        ("write", b"\x00"),
        ("sleep", pause),
        ("write", b"\x01"),
        ("sleep", pause),
        ("write", b"\x02"),
        ("sleep", pause),
    ], "a real sleep after every byte: a busy-wait would starve the other ports"


def test_frame_time_grows_with_the_pause() -> None:
    plain = fake_port(FakeOps())
    slow = fake_port(FakeOps(), slot_gap_us=50)

    assert plain.frame_time_s(512) == pytest.approx((176 + 20 + 513 * 44) / 1e6)
    assert slow.frame_time_s(512) == pytest.approx((176 + 20 + 513 * (44 + 50 + dp.SLEEP_JITTER_US)) / 1e6)
