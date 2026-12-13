; fastlink: bit-banged serial at fixed rates on the KIM-1 TTY lines.
;
; TTY in is 6530-002 port A bit 7 ($1740), TTY out port B bit 0 ($1742);
; both idle high and a start bit is low.  Routines are in fastlink.s;
; docs/fastlink.md describes the API, the timing and the handoff from
; kimtape's loader.

.ifndef FL_CLOCK
FL_CLOCK = 1000000
.endif

FL_SAD    = $1740               ; TTY in on bit 7
FL_SBD    = $1742               ; TTY out on bit 0

; Handoff from kimtape's loader: FL_CELL holds the rate the host left the
; line at, as baud / 2400, and FL_CELL+1 that code EOR FL_MAGIC.  Anything
; else means the program was started some other way.
FL_CELL   = $17E5
FL_MAGIC  = $A5

FL_9600   = 9600 / 2400
FL_19200  = 19200 / 2400
FL_38400  = 38400 / 2400

; cycles from a byte's last data sample to the next poll for a start bit
FL_TURNAROUND = 32

; A branch whose timing must not change: assert it does not cross a page.
.macro fl_timed insn, target
      insn target
      fl_samepage target, "timed branch crosses a page"
.endmacro

.macro fl_samepage target, message
  .ifndef ::FL_RELOCATED
      .assert >(target) = >*, lderror, message
  .endif
.endmacro

; Burn exactly n cycles; touches Y and N/Z only.  Its loop must not cross a
; page, which the linker checks unless FL_RELOCATED is defined: code that is
; moved after linking checks for itself.
.macro fl_delay n
  .local loop
  .if ((n) < 0) .or ((n) = 1)
    .error "fl_delay: impossible cycle count"
  .elseif (n) >= 11
    .if (((n) - 1) .mod 5) = 1
      ldy #((n) - 1) / 5 - 1
loop: dey
      bne loop
      fl_samepage loop, "fl_delay loop crosses a page"
      fl_delay 6
    .else
      ldy #((n) - 1) / 5
loop: dey
      bne loop
      fl_samepage loop, "fl_delay loop crosses a page"
      fl_delay (((n) - 1) .mod 5)
    .endif
  .elseif ((n) .mod 2) = 1
      bit $00
      fl_delay (n) - 3
  .elseif (n) > 0
      nop
      fl_delay (n) - 2
  .endif
.endmacro

; CRC-16/XMODEM of A into the two bytes at crc (low, high), after Greg
; Cook; preserves X, uses Y.
.macro fl_crc_update crc
      eor crc+1
      sta crc+1
      lsr a
      lsr a
      lsr a
      lsr a
      tay
      asl a
      eor crc
      sta crc
      tya
      eor crc+1
      sta crc+1
      asl a
      asl a
      asl a
      tay
      asl a
      asl a
      eor crc+1
      sta crc+1
      tya
      rol a
      eor crc
      ldy crc+1
      sta crc+1
      sty crc
.endmacro

; fastlink.s
.global fl_init                 ; take the loader's handoff: A = rate code, 0 if none
.global fl_select               ; A = rate code (0 = monitor); C = 1 if not built in
.global fl_rate                 ; the rate code in use
.global fl_putc                 ; A out; A/X/Y preserved
.global fl_getc                 ; -> A in; X/Y preserved
.global fl_recv                 ; A = timeout (0 = none) -> fl_buf; C = 1 on timeout
.global fl_send                 ; A = count (0 = 256), X/Y = address
.global fl_purge                ; wait for the line to stay idle
.global fl_crc                  ; A into fl_crcv; X preserved
.global fl_crcv                 ; 2 bytes: CRC-16/XMODEM, low byte first
.global fl_buf                  ; 256 bytes the program provides
