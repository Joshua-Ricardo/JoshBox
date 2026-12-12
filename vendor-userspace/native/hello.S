/* Side-effect-free initial ARM EABI launch probe. */
.syntax unified
.arm
.global _start
.text
_start:
    mov r0, #1
    adr r1, response
    mov r2, #response_end-response
    mov r7, #4
    svc #0
    cmp r0, #response_end-response
    movne r0, #1
    moveq r0, #0
    mov r7, #1
    svc #0
response:
    .ascii "JOSHBOX_NATIVE_OK\n"
response_end:
.section .note.GNU-stack,"",%progbits
