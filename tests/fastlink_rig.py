"""Build fastlink with a test program, and run it on a simulated KIM-1."""

import random
import subprocess
from pathlib import Path

from kimulator.tty import Board

from kimtape import fastlink

HERE = Path(__file__).resolve().parent
HARNESS = HERE / "fastlink_harness.s"
ORG = 0x0200
ECHO, CHARS, INIT, SELECT, CRC, PURGE, RECV, SERVE = range(0, 24, 3)
CONFIG = """\
MEMORY { RAM: start = $%04X, size = $1000, file = %%O; }
SEGMENTS {
    CODE: load = RAM, type = rw;
    DATA: load = RAM, type = rw;
    BSS: load = RAM, type = bss, define = yes;
}
"""


def assemble(work, org=ORG, harness=HARNESS):
    """Link fastlink.s with harness at org in work; return (image, labels)."""
    work = Path(work)
    objs = []
    for src in (harness, fastlink.ASM / "fastlink.s"):
        obj = work / (src.stem + ".o")
        subprocess.run(
            ["ca65", "-g", "-I", str(fastlink.ASM), "-o", str(obj), str(src)],
            check=True,
        )
        objs.append(str(obj))
    cfg, out, lbl = work / "t.cfg", work / "t.bin", work / "t.lbl"
    cfg.write_text(CONFIG % org, encoding="ascii")
    subprocess.run(
        ["ld65", "-C", str(cfg), "-Ln", str(lbl), "-o", str(out)] + objs,
        check=True,
        capture_output=True,
    )
    labels = {}
    for line in lbl.read_text(encoding="ascii").splitlines():
        _, value, name = line.split()
        labels.setdefault(name.lstrip("."), int(value, 16))
    return out.read_bytes(), labels


class Rig:
    """The harness on a board whose host sends and listens at ``rate``.

    err: host clock error (0.03 is 3% slow); gaps: up to that many bit times
    idle between host characters, at random; stop: host stop bits.
    """

    def __init__(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self, built, rate, err=0.0, gaps=0.0, stop=None, echo=True
    ):
        image, self.labels = built
        rng = random.Random(rate)
        self.period = 1e6 / (rate or 9600) * (1 + err)
        self.board = Board(
            self.period,
            fastlink.stop_bits(rate or 9600) if stop is None else stop,
            echo=echo,
            gap=lambda: rng.random() * gaps * self.period,
        )
        self.board.load(ORG, image)
        self.board.mpu.sp = 0xFF
        self.stop = self.labels["stop"]
        self.heard = bytearray()
        if rate:
            assert self.call(SELECT, a=fastlink.code(rate)) == self.stop

    def call(self, entry, a=0, limit=5_000_000, stops=()):
        """Run from a harness entry until it stops; return the PC."""
        mpu = self.board.mpu
        mpu.pc, mpu.a = ORG + entry, a
        return self.run(limit, stops)

    def run(self, limit=5_000_000, stops=()):
        """Run until the harness stops or limit cycles pass, hearing the line."""
        board, end = self.board, self.board.mpu.processorCycles + limit
        stops = {self.stop, *stops}
        while board.mpu.processorCycles < end:
            pc = board.run(500, stops)
            self.heard += bytes(b for b, _ in board.received())
            if pc in stops:
                break
        board.mpu.processorCycles += int(15 * self.period)
        self.heard += bytes(b for b, _ in board.received())
        return board.mpu.pc

    def send(self, data, delay=0):
        """Queue bytes from the host, starting delay cycles from now."""
        self.board.uart.send(data, self.board.mpu.processorCycles + delay)

    def listen(self, count, limit=2_000_000):
        """Run until count bytes have been heard in all; return them."""
        board, end = self.board, self.board.mpu.processorCycles + limit
        while len(self.heard) < count and board.mpu.processorCycles < end:
            board.run(500, {self.stop})
            self.heard += bytes(b for b, _ in board.received())
        return bytes(self.heard)
