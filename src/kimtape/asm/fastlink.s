; fastlink: bit-banged serial for the KIM-1 TTY at 9600, 19200 and 38400
; baud, with the ROM monitor's GETCH and OUTCH as the fallback (rate 0).
;
; Receiving takes each byte's 8 data bits a fixed number of cycles apart
; from the start edge it saw, and polls again 32 cycles after the last data
; bit, so a sender must allow that between bytes: one stop bit is enough at
; 9600 and 19200, 38400 needs two.  Bytes go out with two stop bits.  The
; line echoes what the host sends, so the first byte of a reply waits two
; bit times.
;
; Uses no zero page.  The program provides fl_buf, 256 bytes anywhere.
; Assemble with -D FL_OWNSEG=1 to put the timed code in segment FLCODE
; rather than CODE; either way the linker checks no timed loop crosses a
; page.

        .setcpu "6502"
        .include "fastlink.inc"

KIM_GETCH = $1E5A
KIM_OUTCH = $1EA0
TXSTOP  = 2                     ; stop bits sent
PURGE   = 9                     ; idle 256 * 11 cycle passes that end a purge

.ifdef FL_OWNSEG
        .segment "FLCODE"
.else
        .segment "CODE"
.endif

; One rate's receive and transmit code.
;
; first: entered 8 cycles after listen's poll saw the line low (BPL taken,
; JMP indirect).  wait: entered with X the index of the next byte.  Both
; reach the first data sample 1.5 bits after the median edge they can have
; seen: listen polls every 11 cycles, edge every 7.  Each byte goes to
; fl_buf,X with a sentinel bit that ends its sampling loop; reception ends
; once X reaches fl_buf, the first byte, and returns with C = 0.
.macro fl_block name, rate
.proc name
CYC = (::FL_CLOCK + rate / 2) / rate     ; cycles a bit
wait:   bit FL_SAD              ; the stop bit
        fl_timed bpl, wait
edge:   bit FL_SAD
        fl_timed bmi, edge
        fl_delay 8
first:  lda #$80
        sta fl_buf,x
        fl_delay CYC / 2 - 8
samp:   fl_delay CYC - 16
        lda FL_SAD
        asl a
        ror fl_buf,x
        fl_timed bcc, samp
        cpx fl_buf
        beq done
        inx
        fl_timed bne, wait
done:   clc
        rts

; A out after two idle bits, for the echo of what was received to end
gap:    pha
        fl_delay 2 * CYC - 7
        pla
; A out, start bit at once; X and Y are lost
tx:     sta txb
        lda FL_SBD
        and #$FE
        sta sb0
        ldx #9 + TXSTOP
        clc                     ; start bit
txbit:  lda sb0
        adc #0
        sta FL_SBD
        fl_delay CYC - 23
        sec                     ; stop bits
        ror txb
        dex
        fl_timed bne, txbit
        rts
.endproc
.endmacro

        fl_block r9600, 9600
        fl_block r19200, 19200
        fl_block r38400, 38400

; Wait up to A * 65536 polls 11 cycles apart (0: for ever) for a start bit,
; then receive to fl_buf from index X.  C = 1 on timeout.
listen: sta tries
        ldy #0
        sty count
poll:   bit FL_SAD
        fl_timed bpl, found
        dey
        fl_timed bne, poll
        dec count
        bne poll
        lda tries
        beq poll
        dec tries
        bne poll
        sec
        rts
found:  jmp (vfirst)

        .segment "CODE"

; Take kimtape's handoff if there is one, and clear it so that a later start
; falls back to the monitor.  A = the rate code now in use, 0 for the monitor.
fl_init:
        lda FL_CELL
        tax
        eor #FL_MAGIC
        cmp FL_CELL+1
        beq :+
        ldx #0
:       lda #0
        sta FL_CELL
        sta FL_CELL+1
        txa
        jsr fl_select
        bcc :+
        lda #0
        jsr fl_select
:       lda fl_rate
        rts

; Use rate code A from now on; 0 is the monitor's GETCH and OUTCH at the rate
; it measured.  C = 1, nothing changed, for a rate not built in.
fl_select:
        ldx #NRATES - 1
:       cmp codes,x
        beq :+
        dex
        bpl :-
        sec
        rts
:       sta fl_rate
        txa
        asl a
        tax
        ldy #0
:       lda gaps,x
        sta vgap,y
        lda txvecs,x
        sta vtx,y
        lda firsts,x
        sta vfirst,y
        inx
        iny
        cpy #2
        bne :-
        clc
        rts

; A out; A, X and Y preserved.
fl_putc:
        sta sava
        stx savx
        sty savy
        jsr callgap
        ldx savx
        ldy savy
        lda sava
        rts

; -> A, the next byte in; X and Y preserved.  The monitor's GETCH returns 7
; bits.
fl_getc:
        stx savx
        sty savy
        lda fl_rate
        bne :+
        jsr KIM_GETCH
        jmp :++
:       lda #$FF                ; one byte, to fl_buf+255
        sta fl_buf
        tax
        lda #0
        jsr listen
        lda fl_buf+255
:       ldx savx
        ldy savy
        rts

; Receive a frame to fl_buf: a length byte n, then n bytes.  A = timeout in
; units of 65536 * 11 cycles, 0 for none.  C = 1 on timeout, or at rate 0.
fl_recv:
        ldx fl_rate
        bne :+
        sec
        rts
:       ldx #0
        jmp listen

; Send A bytes (0 for 256) from X/Y, the first after the echo's gap.
fl_send:
        stx sendop+1
        sty sendop+2
        sta scount
        jsr sendop
        jsr callgap
:       dec scount
        beq :++
        inc sendop+1
        bne :+
        inc sendop+2
:       jsr sendop
        jsr calltx
        jmp :--
:       rts

; Return once the line has been idle for PURGE * 256 * 11 cycles.
fl_purge:
        ldx #PURGE
        ldy #0
:       bit FL_SAD
        bpl fl_purge
        dey
        bne :-
        dex
        bne :-
        rts

; Fold A into fl_crcv, CRC-16/XMODEM; X preserved.
fl_crc: fl_crc_update fl_crcv
        rts

callgap:
        jmp (vgap)
calltx: jmp (vtx)

codes:  .byte 0, FL_9600, FL_19200, FL_38400
NRATES = * - codes
gaps:   .addr KIM_OUTCH, r9600::gap, r19200::gap, r38400::gap
txvecs: .addr KIM_OUTCH, r9600::tx, r19200::tx, r38400::tx
firsts: .addr 0, r9600::first, r19200::first, r38400::first

        .segment "DATA"
fl_rate:
        .byte 0
vgap:   .addr KIM_OUTCH
vtx:    .addr KIM_OUTCH
vfirst: .addr 0
sendop: lda $FFFF
        rts

        .segment "BSS"
fl_crcv:
        .res 2
tries:  .res 1
count:  .res 1
scount: .res 1
sava:   .res 1
savx:   .res 1
savy:   .res 1
txb:    .res 1
sb0:    .res 1
