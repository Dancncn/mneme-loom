# The same retrieval in software on RV32IM: quantise the query, scan the
# centroids, scan the probed lists, keep an exact sorted top K. Code, tables and
# corpus sit in memory without wait states, which favours this baseline.
    .equ HOST,   0x20000000   # +0 read command, +4 id, +8 score, +12 done
    .equ TASKS,  0x9000       # dim, lists, centroids, nprobe, k, list table
    .equ QUERY,  0x8000       # Quantised query
    .equ PROBES, 0x8400       # Sorted (score, id) pairs
    .equ TOP,    0x8500
    .section .text
    .globl _start
_start:
    li   s0, HOST
    li   s11, QUERY
command:
    lw   a0, 0(s0)            # Collection
    lw   a1, 0(s0)            # Raw query address
    slli a0, a0, 5
    li   s1, TASKS
    add  s1, s1, a0
    lw   s2, 0(s1)            # Dimension

    mv   t0, s11
    add  t1, s11, s2
    li   t3, 181
    li   t4, 8192
    li   t5, 127
    li   t6, -128
quantise:
    lh   a2, 0(a1)
    mul  a2, a2, t3
    add  a2, a2, t4
    srai a2, a2, 14
    ble  a2, t5, 1f
    mv   a2, t5
1:  bge  a2, t6, 2f
    mv   a2, t6
2:  sb   a2, 0(t0)
    addi a1, a1, 2
    addi t0, t0, 1
    bne  t0, t1, quantise

    lw   s3, 8(s1)            # Centroids are one list with ids from zero
    lw   s4, 4(s1)
    li   s5, 0
    li   s6, PROBES
    mv   s7, s6               # End of the filled part
    lw   t0, 12(s1)
    slli t0, t0, 3
    add  s8, s6, t0           # End of the full table
    jal  scan

    lw   s9, 12(s1)           # Lists left to scan
    li   s10, PROBES
    li   s6, TOP
    mv   s7, s6
    lw   t0, 16(s1)
    slli t0, t0, 3
    add  s8, s6, t0
lists:
    lw   t0, 4(s10)
    slli t0, t0, 4
    lw   t1, 20(s1)
    add  t0, t0, t1
    lw   s3, 0(t0)
    lw   s4, 4(t0)
    lw   s5, 8(t0)
    beqz s4, 1f
    jal  scan
1:  addi s10, s10, 8
    addi s9, s9, -1
    bnez s9, lists

publish:
    beq  s6, s7, finish
    lw   t0, 4(s6)
    lw   t1, 0(s6)
    sw   t0, 4(s0)
    sw   t1, 8(s0)
    addi s6, s6, 8
    j    publish
finish:
    sw   zero, 12(s0)
    j    command

# Scan s4 vectors at s3 with ids from s5 into the table s6..s7, capacity s8.
scan:
    mv   t0, s11
    add  t1, s11, s2
    li   a0, 0
element:
    .set i, 0
    .rept 16
    lb   a2, i(s3)
    lb   a3, i(t0)
    mul  a2, a2, a3
    add  a0, a0, a2
    .set i, i + 1
    .endr
    addi s3, s3, 16
    addi t0, t0, 16
    bne  t0, t1, element

    mv   t2, s7
    bne  s7, s8, append
    lw   t3, -8(s7)           # Full: most candidates lose to the last entry
    blt  a0, t3, next
    bne  a0, t3, replace
    lw   t4, -4(s7)
    bge  s5, t4, next
replace:
    addi t2, s7, -8
    j    insert
append:
    addi s7, s7, 8
insert:
    beq  t2, s6, place
    lw   t3, -8(t2)
    lw   t4, -4(t2)
    blt  a0, t3, place
    bne  a0, t3, shift
    bge  s5, t4, place
shift:
    sw   t3, 0(t2)
    sw   t4, 4(t2)
    addi t2, t2, -8
    j    insert
place:
    sw   a0, 0(t2)
    sw   s5, 4(t2)
next:
    addi s5, s5, 1
    addi s4, s4, -1
    bnez s4, scan
    ret
