"""Transfers driven against the fake KIM-1 monitor on a pty."""

import os
import re

import pytest
from conftest import BAUD, Board, sample_tape

from kimtape import Monitor, Port, Tape, bootstrap, fastlink


def test_load_verify_and_go(cli, board, tmp_path):
    zp, prog = str(tmp_path / "zp.ptp"), str(tmp_path / "prog.ptp")
    want = sample_tape(zp, 0x0000, 0xEF, seed=2)
    want.update(sample_tape(prog, 0x0200, 600, seed=3))
    code, _, err = cli(
        "load",
        "--port",
        board.dev,
        "--baud",
        BAUD,
        "--hex",
        "--verify",
        zp,
        prog,
        "--go",
        "0200",
    )
    board.finish()
    assert code == 0, err
    assert board.go == 0x0200
    assert {a: board.mem.get(a) for a in want} == want
    assert "ok, " in err


def test_dropped_record_is_retried(cli, tmp_path):
    prog = str(tmp_path / "drop.ptp")
    want = sample_tape(prog, 0x0300, 200, seed=4)
    board = Board(drop=3)
    try:
        code, _, err = cli(
            "load",
            "--port",
            board.dev,
            "--baud",
            BAUD,
            "--hex",
            "--verify",
            "--record",
            "24",
            prog,
        )
        board.finish()
    finally:
        board.kill()
    assert code == 0, err
    assert "retrying" in err
    assert {a: board.mem.get(a) for a in want} == want


def test_no_verify_skips_readback(cli, board, tmp_path):
    prog = str(tmp_path / "quick.ptp")
    want = sample_tape(prog, 0x0300, 60, seed=9)
    code, _, err = cli(
        "load", "--port", board.dev, "--baud", BAUD, "--hex", prog, "--no-verify"
    )
    board.finish()
    assert code == 0, err
    assert "verifying" not in err
    assert {a: board.mem.get(a) for a in want} == want


def test_unrecoverable_load_fails(cli, tmp_path):
    prog = str(tmp_path / "bad.ptp")
    sample_tape(prog, 0x0300, 100, seed=7)
    board = Board(drop=-1)  # drop every record
    try:
        code, _, err = cli(
            "load",
            "--port",
            board.dev,
            "--baud",
            BAUD,
            "--hex",
            "--verify",
            prog,
            "--retries",
            "1",
        )
    finally:
        board.kill()
    assert code != 0
    assert "failed to verify after 2 attempts" in err


def test_dump_matches_what_was_loaded(cli, board, tmp_path):
    prog, out = str(tmp_path / "src.ptp"), str(tmp_path / "back.ptp")
    want = sample_tape(prog, 0x0400, 300, seed=5)
    assert cli("load", "--port", board.dev, "--baud", BAUD, prog)[0] == 0
    code, _, err = cli(
        "dump", "--port", board.dev, "--baud", BAUD, "--range", "0400-052B", "-o", out
    )
    assert code == 0, err
    with open(out, "rb") as back:
        assert Tape("back.ptp", back.read()).mem == want


def test_dump_to_stdout(cli, board):
    code, out, err = cli(
        "dump", "--port", board.dev, "--baud", BAUD, "--range", "0000-000F"
    )
    assert code == 0, err
    assert Tape("out.ptp", out.encode()).span == (0x0000, 0x000F)


def test_readback_by_stepping(cli, board, tmp_path):
    prog = str(tmp_path / "step.ptp")
    want = sample_tape(prog, 0x0500, 40, seed=6)
    assert cli("load", "--port", board.dev, "--baud", BAUD, prog)[0] == 0
    port = Port(board.dev, 115200)
    with open(os.devnull, "w", encoding="ascii") as quiet:
        mon = Monitor(port, log=quiet)
        mon.sync()
        got = mon.read_back(0x0500, 0x0527)
    port.close()
    assert got == want


def test_run_only(cli, board):
    code, _, err = cli("run", "--port", board.dev, "--baud", BAUD, "--go", "0200")
    board.finish()
    assert code == 0, err
    assert board.go == 0x0200


def test_xmodem_loads_segments_and_runs_the_program(cli, board, tmp_path):
    zp, prog, extra = (str(tmp_path / n) for n in ("zp.ptp", "prog.ptp", "x.ptp"))
    want = sample_tape(zp, 0x0000, 0xEF, seed=21)
    want.update(sample_tape(prog, 0x0200, 900, seed=22))
    want.update(sample_tape(extra, 0x0A00, 64, seed=23))
    code, _, err = cli(
        "load", "--port", board.dev, "--baud", BAUD, zp, prog, extra, "--go", "0200"
    )
    board.finish()
    assert code == 0, err
    assert "xmodem at 38400 baud" in err and "block 10/10" in err
    assert board.go == 0x0200
    assert {a: board.mem.get(a) for a in want} == want


@pytest.mark.parametrize("rate", ["9600", "38400"])
def test_xmodem_returns_to_the_monitor_for_deposits(cli, board, tmp_path, rate):
    prog = str(tmp_path / "prog.ptp")
    want = sample_tape(prog, 0x0400, 300, seed=24)
    code, _, err = cli(
        "load",
        "--port",
        board.dev,
        "--baud",
        BAUD,
        "--baud-fast",
        rate,
        "--stub-at",
        "0800",
        prog,
        "--deposit",
        "00F1=DAFDFF",
        "--go",
        "0400",
    )
    board.finish()
    assert code == 0, err
    assert "loading xmodem stub ($0800-" in err
    assert board.go == 0x0400
    want.update({0xF1: 0xDA, 0xF2: 0xFD, 0xF3: 0xFF})
    assert {a: board.mem.get(a) for a in want} == want


@pytest.mark.parametrize(
    "fast, tried",
    [((), (38400, 19200, 9600)), (("--baud-fast", "19200"), (19200, 9600))],
)
def test_silent_stub_falls_back_to_hex(
    cli, tmp_path, monkeypatch, fast, tried
):  # pylint: disable=too-many-arguments,too-many-positional-arguments
    monkeypatch.setattr(bootstrap, "START_WAIT", 0.5)
    prog = str(tmp_path / "prog.ptp")
    want = sample_tape(prog, 0x0300, 100, seed=25)
    board = Board(mode="nostub")
    try:
        code, _, err = cli("load", "--port", board.dev, "--baud", BAUD, *fast, prog)
        board.finish()
    finally:
        board.kill()
    assert code == 0, err
    assert re.findall(r"xmodem at (\d+) baud", err) == [str(r) for r in tried]
    assert "falling back to hex" in err
    assert {a: board.mem.get(a) for a in want} == want


def test_no_room_for_the_stub_falls_back_to_hex(cli, board, tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap, "CODE_REGIONS", ((0x0300, 0x0400),))
    prog = str(tmp_path / "prog.ptp")
    want = sample_tape(prog, 0x0300, 100, seed=26)
    code, _, err = cli("load", "--port", board.dev, "--baud", BAUD, prog)
    board.finish()
    assert code == 0, err
    assert "no free RAM" in err and "falling back to hex" in err
    assert {a: board.mem.get(a) for a in want} == want


def test_memory_that_does_not_hold_stops_the_load(cli, board, tmp_path):
    prog = str(tmp_path / "rom.ptp")
    sample_tape(prog, 0x13C0, 0x80, seed=27)
    code, _, err = cli("load", "--port", board.dev, "--baud", BAUD, prog)
    assert code != 0
    assert "memory at $1400 did not hold" in err


def hex_load(board, prog, *extra, baud="2400"):
    """Arguments to load prog with hex records."""
    return ("load", "--port", board.dev, "--baud", baud, "--hex", prog) + extra


def test_streams_long_records_and_trusts_the_checksums(cli, board, tmp_path):
    prog = str(tmp_path / "prog.ptp")
    want = sample_tape(prog, 0x0300, 600, seed=31)
    code, _, err = cli(*hex_load(board, prog))
    board.finish()
    assert code == 0, err
    assert "streaming 11 bit frames" in err and "record 3/3" in err
    assert "verifying" not in err
    assert {a: board.mem.get(a) for a in want} == want


@pytest.mark.parametrize(
    "board_kw, extra, size, resumed",
    [
        ({"drop": 4, "mode": "err"}, ("--record", "24"), 240, "record 3 of 10"),
        ({"mode": "nostream"}, (), 100, "record 1 of 1"),
    ],
)
def test_hex_streaming_trouble_resumes_lock_step(
    cli, tmp_path, board_kw, extra, size, resumed
):  # pylint: disable=too-many-arguments,too-many-positional-arguments
    prog = str(tmp_path / "prog.ptp")
    want = sample_tape(prog, 0x0300, size, seed=32)
    board = Board(**board_kw)
    try:
        code, _, err = cli(*hex_load(board, prog, *extra))
        board.finish()
    finally:
        board.kill()
    assert code == 0, err
    assert "resuming at %s, lock-step" % resumed in err
    assert {a: board.mem.get(a) for a in want} == want


def test_a_load_the_monitor_keeps_refusing_fails(cli, tmp_path):
    prog = str(tmp_path / "prog.ptp")
    sample_tape(prog, 0x0300, 100, seed=34)
    board = Board(drop=-1, mode="err")
    try:
        code, _, err = cli(*hex_load(board, prog, "--retries", "1"))
    finally:
        board.kill()
    assert code != 0
    assert "the monitor did not take prog.ptp" in err


def test_monitor_rate_is_switched_and_restored(cli, board, tmp_path):
    prog = str(tmp_path / "prog.ptp")
    want = sample_tape(prog, 0x0300, 300, seed=35)
    code, _, err = cli(
        *hex_load(board, prog, "--monitor-baud", "4800", "--go", "0300", baud="1200")
    )
    board.finish()
    assert code == 0, err
    assert "monitor at 4800 baud (CNTL30 $0A), streaming 11 bit frames" in err
    assert "monitor at 1200 baud (CNTL30 $37), streaming 11 bit frames" in err
    assert board.mem[0x17F2] == 0x37 and board.go == 0x0300
    assert {a: board.mem.get(a) for a in want} == want


@pytest.mark.parametrize(
    "baud, extra, switch",
    [("1200", (), "4800"), ("1200", ("--monitor-baud", "0"), None), ("9600", (), None)],
)
def test_monitor_baud_default(
    cli, board, tmp_path, baud, extra, switch
):  # pylint: disable=too-many-arguments,too-many-positional-arguments
    """Hex records go at 4800 unless --baud is as fast or the user opts out."""
    prog = str(tmp_path / "prog.ptp")
    want = sample_tape(prog, 0x0300, 100, seed=37)
    code, _, err = cli(*hex_load(board, prog, *extra, baud=baud))
    board.finish()
    assert code == 0, err
    rates = re.findall(r"monitor at (\d+) baud", err)
    assert rates == [switch or baud, baud]
    assert {a: board.mem.get(a) for a in want} == want


@pytest.mark.parametrize("command", ["load", "dump"])
def test_monitor_lost_at_the_switched_rate_says_how_to_stay(cli, tmp_path, command):
    prog = str(tmp_path / "prog.ptp")
    sample_tape(prog, 0x0300, 100, seed=38)
    board = Board(mode="fixed")
    try:
        args = hex_load(board, prog, baud="1200")
        if command == "dump":
            args = ("dump",) + args[1:5] + ("--range", "0300-0310")
        code, _, err = cli(*args)
        assert code != 0
        assert "no answer at 4800 baud" in err
        assert "retry with --monitor-baud 0 to keep it at 1200" in err
        code, _, err = cli(*(args + ("--monitor-baud", "0")))
        assert code == 0, err
    finally:
        board.kill()


def test_lost_stub_record_is_caught(cli, tmp_path):
    prog = str(tmp_path / "prog.ptp")
    want = sample_tape(prog, 0x0400, 300, seed=36)
    board = Board(drop=1)
    try:
        code, _, err = cli(
            "load", "--port", board.dev, "--baud", "2400", "--stub-at", "0800", prog
        )
        board.finish()
    finally:
        board.kill()
    assert code == 0, err
    assert "did not load" in err and "xmodem at 19200 baud" in err
    assert {a: board.mem.get(a) for a in want} == want


def test_tune_reports_the_fastest_settings(cli, board):
    code, _, err = cli(
        "tune",
        "--port",
        board.dev,
        "--baud",
        "2400",
        "--rates",
        "2400,9600",
        "--range",
        "0200-02FF",
    )
    assert code == 0, err
    assert "  2400     11     255  stream     ok" in err
    assert "  9600     10     255  lock-step  ok" in err
    assert (
        "fastest: kimtape load --port %s --baud 2400 --monitor-baud" % board.dev in err
    )


def test_handoff_leaves_the_link_for_the_program(cli, board, tmp_path):
    prog = str(tmp_path / "prog.ptp")
    want = sample_tape(prog, 0x0200, 300, seed=25)
    code, _, err = cli(
        "load", "--port", board.dev, "--baud", BAUD, prog, "--go", "0200", "--handoff"
    )
    board.finish()
    assert code == 0, err
    assert "link left at 38400 baud" in err
    assert board.go == 0x0200
    want.update(fastlink.handoff(38400))
    assert {a: board.mem.get(a) for a in want} == want


@pytest.mark.parametrize("extra", [(), ("--go", "0200", "--hex")])
def test_handoff_needs_go_and_the_loader(cli, board, tmp_path, extra):
    prog = str(tmp_path / "prog.ptp")
    sample_tape(prog, 0x0200, 10, seed=26)
    code, _, err = cli(
        "load", "--port", board.dev, "--baud", BAUD, prog, "--handoff", *extra
    )
    assert code == 1
    assert "--handoff needs --go" in err
