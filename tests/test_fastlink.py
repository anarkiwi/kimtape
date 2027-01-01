"""fastlink's 6502 routines on a simulated KIM-1 with bit-level TTY lines, and
the host side over a pty."""

import binascii
import os
import random
import subprocess
import tty

import pytest
from fastlink_rig import CHARS, CRC, ECHO, INIT, ORG, PURGE, RECV, SELECT, SERVE
from fastlink_rig import Rig, assemble
from kimulator.tty import Board, Host
from retrochipmap import export

from kimtape import bootstrap, fastlink
from kimtape.port import Port
from kimtape.stub import STUBS
from kimtape.xmodem import Sender

KIM_GETCH, KIM_OUTCH = 0x1E5A, 0x1EA0
POLLS = 65536 * 11


@pytest.fixture(name="built", scope="module")
def built_fixture(tmp_path_factory):
    """The harness linked with fastlink at ORG."""
    return assemble(tmp_path_factory.mktemp("fastlink"))


def test_addresses_are_retrochipmaps():
    args = ["kim1", "--labels", "ports,monitor", "--prefix", "FL_", "--check"]
    names = ["SAD", "SBD", "GETCH", "OUTCH", "START"]
    path = os.path.join(fastlink.ASM, "fastlink_kim1.inc")
    assert export.main([*args, *names, "--output", path]) == 0


def frame(rng, size):
    """A length byte, then that many random bytes."""
    return bytes([size]) + bytes(rng.randrange(256) for _ in range(size))


@pytest.mark.parametrize("rate", fastlink.RATES)
@pytest.mark.parametrize("err", [-0.03, 0.0, 0.03])
def test_frames_come_back_within_three_percent(built, rate, err):
    rig = Rig(built, rate, err=err, gaps=1.5)
    rig.board.mpu.pc = ORG + ECHO
    rng = random.Random(rate)
    for size in (0, 1, 7, 128, 255):
        sent = frame(rng, size)
        rig.heard.clear()
        rig.send(sent, 100)
        assert rig.listen(2 * len(sent)) == sent + sent


@pytest.mark.parametrize("rate", fastlink.RATES)
@pytest.mark.parametrize("err", [-0.06, 0.06])
def test_a_host_six_percent_off_is_misheard(built, rate, err):
    rig = Rig(built, rate, err=err)
    rig.board.mpu.pc = ORG + ECHO
    sent = frame(random.Random(1), 64)
    rig.send(sent, 100)
    assert rig.listen(2 * len(sent), 500_000) != sent + sent


@pytest.mark.parametrize("rate", fastlink.RATES)
def test_characters_one_at_a_time(built, rate):
    rig = Rig(built, rate, err=0.02)
    rig.board.mpu.pc = ORG + CHARS
    for char in b"KIM\r\x00\xff":
        rig.heard.clear()
        rig.send(bytes([char]), 5000)
        assert rig.listen(2) == bytes([char, char])


def test_reply_waits_for_the_echo_to_end(built):
    rig = Rig(built, 19200)
    rig.board.mpu.pc = ORG + CHARS
    rig.send(b"\x00", 100)
    assert rig.listen(2) == b"\x00\x00"
    pb0 = rig.board.pb0
    start = next(t for t, v in zip(pb0.times, pb0.levels) if v == 0)
    assert start >= rig.board.uart.busy + rig.period


def test_receive_times_out(built):
    rig = Rig(built, 38400)
    began = rig.board.mpu.processorCycles
    assert rig.call(RECV, a=2) == rig.stop
    assert rig.board.mpu.p & 1
    assert 2 * POLLS <= rig.board.mpu.processorCycles - began < 2.1 * POLLS


def test_receive_waits_for_ever_with_no_timeout(built):
    rig = Rig(built, 38400)
    assert rig.call(RECV, a=0, limit=4 * POLLS) != rig.stop
    rig.send(b"\x01\x5a")
    assert rig.run() == rig.stop
    assert not rig.board.mpu.p & 1
    assert bytes(rig.board.mem.data[rig.labels["fl_buf"] :][:2]) == b"\x01\x5a"


def test_receive_needs_a_rate(built):
    rig = Rig(built, 0)
    assert rig.call(RECV, a=1, limit=10_000) == rig.stop
    assert rig.board.mpu.p & 1


@pytest.mark.parametrize("rate", fastlink.RATES)
def test_init_takes_the_handoff_once(built, rate):
    rig = Rig(built, 0)
    for addr, value in fastlink.handoff(rate).items():
        rig.board.mem.data[addr] = value
    assert rig.call(INIT) == rig.stop
    assert rig.board.mpu.a == fastlink.code(rate)
    assert rig.board.mem.data[rig.labels["fl_rate"]] == fastlink.code(rate)
    assert rig.board.mem.data[fastlink.CELL : fastlink.CELL + 2] == b"\0\0"
    assert rig.call(INIT) == rig.stop
    assert rig.board.mpu.a == 0


@pytest.mark.parametrize("cell", [b"\x10\x10", b"\x01\xa4", b"\x00\x00"])
def test_init_without_a_valid_handoff_uses_the_monitor(built, cell):
    rig = Rig(built, 38400)
    rig.board.load(fastlink.CELL, cell)
    assert rig.call(INIT) == rig.stop
    assert rig.board.mpu.a == 0
    rig.board.mpu.pc = ORG + CHARS
    assert rig.run(10_000, {KIM_GETCH}) == KIM_GETCH


def test_select_refuses_a_rate_not_built_in(built):
    rig = Rig(built, 19200)
    assert rig.call(SELECT, a=fastlink.code(2400)) == rig.stop
    assert rig.board.mpu.p & 1
    assert rig.board.mem.data[rig.labels["fl_rate"]] == fastlink.code(19200)


def test_monitor_rate_sends_through_outch(built):
    rig = Rig(built, 0)
    rig.board.mpu.pc = rig.labels["fl_send"]
    rig.board.mpu.a, rig.board.mpu.x, rig.board.mpu.y = 1, 0x00, 0x03
    assert rig.run(10_000, {KIM_OUTCH}) == KIM_OUTCH


def test_crc_matches_the_host(built):
    rig = Rig(built, 9600)
    data = frame(random.Random(5), 200)
    rig.board.load(rig.labels["fl_buf"], data)
    assert rig.call(CRC) == rig.stop
    crc = rig.board.mem.data[rig.labels["fl_crcv"] :][:2]
    assert int.from_bytes(crc, "little") == binascii.crc_hqx(data, 0)


def test_purge_waits_for_a_quiet_line(built):
    rig = Rig(built, 19200)
    rig.send(bytes(range(40)), 1000)
    assert rig.call(PURGE) == rig.stop
    quiet = rig.board.mpu.processorCycles - rig.board.uart.busy
    assert 9 * 256 * 11 <= quiet < 10 * 256 * 11 + 200


def test_a_timed_loop_across_a_page_fails_to_link(tmp_path):
    assemble(tmp_path, org=0x0200)
    failures = 0
    for org in range(0x0201, 0x0300, 7):
        try:
            assemble(tmp_path, org=org)
        except subprocess.CalledProcessError as err:
            assert b"crosses a page" in err.stderr
            failures += 1
    assert failures


@pytest.mark.parametrize("rate", fastlink.RATES)
def test_loader_hands_the_link_to_the_program(built, rate):
    image, labels = built
    mem = dict(zip(range(ORG, ORG + len(image)), image))
    mem.update(fastlink.handoff(rate))
    stub = STUBS[rate]
    code, data = bootstrap.layout(stub, mem)
    board = Board(1e6 / rate, bootstrap.stop_bits(stub))
    board.load(code, bootstrap.relocate(stub, code, data))
    sender = Sender(bootstrap.payload(stub, mem, data, ORG + SERVE), echo=True)
    board.mpu.pc = code + stub["entry"]
    assert Host(board, sender, latency=300).converse({ORG + SERVE}) == ORG + SERVE
    board.run(20_000, {labels["fl_recv"]})
    assert board.mem.data[labels["fl_rate"]] == fastlink.code(rate)
    sent = frame(random.Random(rate), 90)
    board.received()
    board.uart.send(sent, board.mpu.processorCycles + 500)
    heard = bytearray()
    end = board.mpu.processorCycles + 1_000_000
    while len(heard) < 2 * len(sent) and board.mpu.processorCycles < end:
        board.run(500)
        heard += bytes(b for b, _ in board.received())
    assert heard == sent + sent


def test_rate_arithmetic():
    assert [fastlink.cycles(r) for r in fastlink.RATES] == [104, 52, 26]
    assert [fastlink.stop_bits(r) for r in fastlink.RATES] == [1, 1, 2]
    assert [fastlink.frame(r) for r in fastlink.RATES] == [10, 10, 11]
    assert fastlink.handoff(38400) == {0x17E5: 16, 0x17E6: 16 ^ 0xA5}


def test_main_prints_the_include_directory(capsys):
    fastlink.main([])
    assert capsys.readouterr().out.strip() == str(fastlink.ASM)
    fastlink.main(["--source"])
    assert capsys.readouterr().out.strip().endswith("fastlink.s")
    assert (fastlink.ASM / "fastlink.inc").is_file()


@pytest.fixture(name="pty_link")
def pty_link_fixture():
    """A pty master, and a Port on its slave."""
    master, slave = os.openpty()
    tty.setraw(master)
    port = Port(os.ttyname(slave), 9600)
    yield master, port
    port.close()
    os.close(slave)
    os.close(master)


def test_link_swallows_the_echo_and_reads_the_reply(pty_link):
    master, port = pty_link
    link = fastlink.Link(port, 38400)
    assert (port.baud, port.frame) == (38400, 11)
    assert link.rate == 38400 and link.char_time == 11 / 38400
    os.write(master, b"\x02ab\x01z")
    assert link.send(b"\x02ab")
    assert os.read(master, 16) == b"\x02ab"
    assert link.recv(2, 0.5) == b"\x01z"
    assert link.recv(1, 0.05) == b""


def test_link_reports_a_bad_echo(pty_link):
    master, port = pty_link
    link = fastlink.Link(port, 19200)
    os.write(master, b"xy")
    assert not link.send(b"ab")
    os.write(master, b"junk")
    link.discard(0.05)
    assert link.recv(1, 0.05) == b""


def test_link_without_echo_and_at_the_rate_already(pty_link):
    _, port = pty_link
    port.set_rate(9600, 10)
    port.rx += b"kept"
    link = fastlink.Link(port, 9600, echo=False)
    assert link.send(b"hello")
    assert link.recv(4, 0.1) == b"kept"
