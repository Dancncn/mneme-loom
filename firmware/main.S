    .section .text
    .globl _start
_start:
    li   t0, 0x1000       # Host job descriptor
    li   t1, 0x2000       # Accelerator MMIO
    lw   t2, 0(t0)
    sw   t2, 0(t1)        # CONFIG permits lookup while the CPU loads bases
    lw   t3, 4(t0)
    sw   t3, 4(t1)        # START with packed B and A addresses

    andi t2, t2, 255      # Low byte of CONFIG is the result count
    li   t0, 1
    beqz t2, finish
next_result:
    lw   t3, 8(t1)        # RESULT blocks until the mailbox is full
    sw   t3, 12(t1)       # PUBLISH
    addi t2, t2, -1
    bnez t2, next_result
finish:
    sw   t0, 16(t1)       # DONE = 1
park:
    j    park
