; Test program for fastlink: a jump table of small loops the tests run on a
; simulated KIM-1 with bit-level TTY lines.

        .setcpu "6502"
        .include "fastlink.inc"

        .segment "CODE"
        jmp echo                ; +0  frames back as received, until a timeout
        jmp chars               ; +3  fl_getc to fl_putc, for ever
        jmp init                ; +6  fl_init, then stop
        jmp select              ; +9  fl_select A, then stop
        jmp crc                 ; +12 CRC of fl_buf[0..fl_buf[0]], then stop
        jmp purge               ; +15 fl_purge, then stop
        jmp recv                ; +18 fl_recv with timeout A, then stop
        jmp serve               ; +21 fl_init, then echo

stop:   jmp stop

echo:   lda #2
        jsr fl_recv
        bcs stop
        lda fl_buf
        clc
        adc #1
        ldx #<fl_buf
        ldy #>fl_buf
        jsr fl_send
        jmp echo

chars:  jsr fl_getc
        jsr fl_putc
        jmp chars

init:   jsr fl_init
        jmp stop

select: jsr fl_select
        jmp stop

crc:    lda #0
        sta fl_crcv
        sta fl_crcv+1
        tax
:       lda fl_buf,x
        jsr fl_crc
        cpx fl_buf
        beq stop
        inx
        bne :-

purge:  jsr fl_purge
        jmp stop

recv:   jsr fl_recv
        jmp stop

serve:  jsr fl_init
        jmp echo

        .segment "BSS"
fl_buf: .res 256
