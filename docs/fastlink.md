# fastlink: fast serial for programs on the KIM-1

The ROM monitor's TTY routines top out at 9600 baud and strip bit 7. fastlink
is a small 6502 library that bit-bangs the same TTY lines at 9600, 19200 and
38400 baud at 1 MHz, 8 data bits, with the monitor's routines as its fallback;
`kimtape.fastlink` is the host's side. kimtape's XMODEM loader can hand the
line to the program it starts at the rate it loaded at, so a program can talk
fast from its first instruction. KIMDOS's remote mode is built on it.

## Files

The 6502 source ships in the kimtape package:

```sh
python -m kimtape.fastlink            # the directory: fastlink.inc, fastlink.s
python -m kimtape.fastlink --source   # fastlink.s itself
```

```sh
FL=$(python -m kimtape.fastlink)
ca65 -I $FL -o fastlink.o $FL/fastlink.s
ca65 -I $FL -o prog.o prog.s          # prog.s: .include "fastlink.inc"
ld65 -C prog.cfg -o prog.bin prog.o fastlink.o
```

The program provides `fl_buf`, 256 bytes anywhere in RAM. The library uses no
zero page, about 620 bytes of code and initialised data (`CODE`, `DATA`, the
latter self-modified, so in RAM) and 10 bytes of `BSS`.

kimtape's XMODEM stub (`stub/xmodem.s`) is built from the same macros:
`fl_delay`, `fl_crc_update`, `FL_SAD`/`FL_SBD`.

## API

| Routine | In | Out |
| --- | --- | --- |
| `fl_init` | | takes the loader's handoff, below, and clears it; A = rate code in use, 0 for the monitor |
| `fl_select` | A = rate code: 0, 4, 8 or 16 | C = 1 and nothing changed for a rate not built in |
| `fl_putc` | A | sends A after two idle bit times; A, X, Y preserved |
| `fl_getc` | | A = next byte; X, Y preserved; waits for ever |
| `fl_recv` | A = timeout, units of 65536 × 11 cycles (0.72 s), 0 for none | `fl_buf` = a length byte n then n bytes; C = 1 on timeout, or at rate 0 |
| `fl_send` | A = count (0 for 256), X/Y = address | sends, the first byte after two idle bit times |
| `fl_purge` | | returns once the line has been idle 25 ms |
| `fl_crc` | A | folds A into `fl_crcv` (2 bytes, low first), CRC-16/XMODEM; X preserved |

`fl_rate` holds the rate code: baud / 2400, so 4, 8 or 16; 0 means the
monitor's GETCH and OUTCH, at whatever rate the monitor measured at reset.
Until `fl_init` or `fl_select` runs, the library uses the monitor. The
monitor's GETCH returns 7 bits, and `fl_recv` needs a fast rate.

Every routine runs with interrupts as the caller left them; the timing assumes
none arrive, so mask them (kimtape's loader starts programs with I set).

`fastlink.inc` also defines `FL_CELL`, `FL_MAGIC`, `FL_9600`, `FL_19200`,
`FL_38400` and `FL_TURNAROUND`.

## Timing

TTY in is 6530-002 port A bit 7 (`$1740`), out is port B bit 0 (`$1742`);
both idle high. On a KIM-1 the output line is PB0 AND the input, so the host
hears everything it sends echoed back unless PB0 is held low.

Receiving waits for a start bit polling every 11 cycles (the first byte of a
frame) or every 7 (the rest), then samples the 8 data bits a fixed number of
cycles apart, the first 1.5 bits after the median edge it can have seen. A
host whose clock is within about 4% of the board's is heard; the tests run
±3%. After a byte's last data sample the receiver takes 32 cycles
(`FL_TURNAROUND`) before it polls for the next start bit, so a sender allows
that: at 9600 and 19200 one stop bit covers it, at 38400 (26 cycles a bit)
the host sends two. `kimtape.fastlink.stop_bits(rate)` is that rule.

Bytes go out with two stop bits, which any host receiver takes. The first byte
of a reply waits two bit times, so it cannot start inside the stop bit of the
echo of the last byte received.

| Rate | Cycles a bit | Host frame | Board frame |
| --- | --- | --- | --- |
| 9600 | 104 | 8N1 | 8N2 |
| 19200 | 52 | 8N1 | 8N2 |
| 38400 | 26 | 8N2 | 8N2 |

Each rate's code is assembled from the same macro; `-D FL_CLOCK=...` builds
for another clock. A taken branch that crosses a page costs a cycle, so the
linker checks that no timed loop does: assemble with `-D FL_OWNSEG=1` to put
the timed code in its own segment, `FLCODE`, and place that where the check
passes. If the linker reports `timed branch crosses a page` or `fl_delay loop
crosses a page`, move `FLCODE` or what precedes it by a few bytes.

## Echo

`fl_recv` and `fl_getc` leave PB0 high, so the echo reaches the host, which
discards it: `kimtape.fastlink.Link.send` reads back exactly what it sent and
reports whether it matched, which also catches a bad line. The protocol must be
half duplex: the host does not send while the board replies.

## The loader's handoff

`kimtape load --handoff --go ADDR` (or `Bootstrap(..., handoff=True)`) loads
through the XMODEM stub as usual and also writes the handoff cell, then starts
the program and leaves the host's port at the stub's rate and frame:

| Address | Contents |
| --- | --- |
| `FL_CELL` = `$17E5` | rate code, baud / 2400 |
| `$17E6` | rate code EOR `FL_MAGIC` (`$A5`) |

The cell is in the 6530-002's RAM just below the monitor's variables. The
program starts with the zero page and the monitor's rate as they were, SP =
`$FF`, interrupts masked and decimal mode clear. Its first act should be
`jsr fl_init`, which checks the cell, selects that rate and clears the cell.
Started any other way (the keypad, `G` from the monitor, `--go` without
`--handoff`), the cell is not valid, or was cleared at the last start, and the
program falls back to the monitor's routines: the host must then talk at the
monitor's rate. A program that returns to the monitor leaves the line at the
monitor's rate too.

The loader tries 38400, then 19200, then 9600; `Bootstrap.rate` says which one
the program got, `None` if none worked and hex records were sent instead (no
handoff then).

## Host side

```python
from kimtape import Monitor, Port, fastlink
from kimtape.bootstrap import Bootstrap

port = Port("/dev/ttyUSB0", 1200)
mon = Monitor(port)
mon.sync()
loader = Bootstrap(mon, fastlink.RATES[::-1], handoff=True)
if loader.load(program, go=0x2000) and loader.rate:
    link = fastlink.Link(port, loader.rate)
    link.send(b"\x02hi")              # True once the echo is back
    reply = link.recv(3, timeout=1.0)
```

`fastlink.Link(port, rate)` sets the port's rate and frame unless it is there
already; `echo=False` for a line without the hardware echo. `recv(count,
timeout)` returns what arrived in time; `discard()` drops input until the line
is quiet. kimulator's `link.SimLink` has the same interface over a simulated
KIM-1.
