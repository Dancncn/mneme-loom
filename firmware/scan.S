# Control firmware for the retrieval engine. The host stream first carries
# (register address, value) pairs ending with a zero address, then commands.
#   bit 31  real-time query, its deadline follows as a second word
#   bit 30  session: signature in bits 11:8, expected queries in bits 7:0
#   bit 29  save the resident pages as a template after this query
    .section .text
    .globl _start
_start:
    li   s0, 0x1000       # Host stream, reads block
    li   s1, 0x2000       # Engine registers
    li   s2, 0x7000       # Completion register
configure:
    lw   a0, 0(s0)
    beqz a0, command
    lw   a1, 0(s0)
    sw   a1, 0(a0)
    j    configure

command:
    lw   a0, 0(s0)
    slli a1, a0, 1
    bltz a1, session
    bltz a0, realtime
start:
    sw   a0, 16(s1)       # START stalls while a template or page is loading
    lw   a2, 20(s1)       # STATUS blocks until the query ends
    sw   a2, 0(s2)
    slli a1, a0, 2
    bgez a1, command
    sw   zero, 24(s1)     # SAVE runs in idle time
    j    command
realtime:
    lw   a3, 0(s0)
    sw   a3, 12(s1)       # DEADLINE
    j    start
session:
    sw   a0, 8(s1)
    j    command
