"""The host's side of fastlink, bit-banged serial on the KIM-1's TTY lines.

The 6502 side is ``asm/fastlink.s`` in this package; ``python -m
kimtape.fastlink`` prints that directory, for ca65's include path.
docs/fastlink.md has the API, the timing and the loader's handoff.
"""

import sys
import time
from pathlib import Path

CLOCK = 1_000_000
RATES = (9600, 19200, 38400)
TURNAROUND = 32  # cycles from a byte's last data sample to the next start poll
CELL = 0x17E5  # handoff: rate code, then the code EOR MAGIC
MAGIC = 0xA5
ASM = Path(__file__).resolve().parent / "asm"


def cycles(rate):
    """Cycles a bit at a rate, as the 6502 code is built for it."""
    return (CLOCK + rate // 2) // rate


def code(rate):
    """The rate code the 6502 side uses: baud / 2400."""
    return rate // 2400


def stop_bits(rate):
    """Stop bits the host sends, so the board polls before the next start bit.

    The slack after the turnaround covers a host fast by 5% over a frame.
    """
    return 1 if cycles(rate) >= TURNAROUND else 2


def frame(rate):
    """Bits a character takes from the host at a rate: start, 8 data, stops."""
    return 9 + stop_bits(rate)


def handoff(rate):
    """Memory the loader writes so the program it starts takes the link at rate."""
    return {CELL: code(rate), CELL + 1: code(rate) ^ MAGIC}


class Link:
    """Half-duplex bytes over a kimtape Port at a fastlink rate.

    ``send`` swallows the KIM-1's hardware echo of what it sent, which comes
    back ahead of any reply; ``echo=False`` for a line without one.
    """

    def __init__(self, port, rate=None, echo=True):
        self.port, self.echo = port, echo
        if rate is not None and (port.baud, port.frame) != (rate, frame(rate)):
            port.set_rate(rate, frame(rate))

    @property
    def rate(self):
        """Bit rate of the port."""
        return self.port.baud

    @property
    def char_time(self):
        """Seconds a character takes on the line."""
        return self.port.char_time

    def send(self, data):
        """Send data; True unless its echo came back different or not at all."""
        self.port.send(data)
        if not self.echo:
            return True
        wait = (len(data) + 4) * self.char_time + 0.2
        return self.recv(len(data), wait) == bytes(data)

    def recv(self, count, timeout):
        """Up to count bytes, fewer if timeout seconds pass first."""
        deadline = time.monotonic() + timeout
        port = self.port
        while len(port.rx) < count:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            port.poll(left)
        out = bytes(port.rx[:count])
        del port.rx[:count]
        return out

    def discard(self, quiet=None):
        """Drop input until the line has been quiet for ``quiet`` seconds."""
        quiet = 20 * self.char_time if quiet is None else quiet
        while self.port.poll(quiet):
            pass
        self.port.take()


def main(argv=None):
    """Print the directory holding fastlink.inc and fastlink.s."""
    argv = sys.argv[1:] if argv is None else argv
    print(ASM / "fastlink.s" if "--source" in argv else ASM)


if __name__ == "__main__":
    main()
