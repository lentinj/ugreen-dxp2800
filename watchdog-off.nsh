# Enter configuration mode (unlock key)
mm 2E 87 -IO -w 1 -n
mm 2E 01 -IO -w 1 -n
mm 2E 55 -IO -w 1 -n
mm 2E 55 -IO -w 1 -n

# Check the chip ID: register 0x20 should read 0x86, 0x21 should read 0x13
mm 2E 20 -IO -w 1 -n
mm 2F -IO -w 1 -n
mm 2E 21 -IO -w 1 -n
mm 2F -IO -w 1 -n

# Select logical device 7 (GPIO), which holds the watchdog registers
mm 2E 07 -IO -w 1 -n
mm 2F 07 -IO -w 1 -n

# Stop the watchdog: zero the timeout (low byte 0x73, high byte 0x74)
mm 2E 73 -IO -w 1 -n
mm 2F 00 -IO -w 1 -n
mm 2E 74 -IO -w 1 -n
mm 2F 00 -IO -w 1 -n

# Leave configuration mode
mm 2E 02 -IO -w 1 -n
mm 2F 02 -IO -w 1 -n
