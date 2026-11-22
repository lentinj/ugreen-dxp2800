#!/usr/bin/env python3
"""Read or set the IT8613E "power state after AC loss" policy.

The code exposing this lives in ug_it86x-sio.ko, toggling configuration APC/PME
control registers of the IT8613. However, it doesn't do anything.

off / last actually mean "defer to the chipset", and on every restart the
firmware sets the settings back to "off", it seems unlikely this code does anything.

Usage: acpower.py [status | on | off | last]   (needs root and /dev/port)
"""
import os
import sys

# Configuration port pair: write a register number to INDEX, then access DATA
INDEX, DATA = 0x2E, 0x2F
ENTER_KEY = (0x87, 0x01, 0x55, 0x55)
EXIT_VALUE = 0x02

REG_CONFIG_CTRL = 0x02
REG_LDN = 0x07
REG_CHIP_ID = (0x20, 0x21)
CHIP_ID = 0x8613

LDN_ENV_CTRL = 0x04
REG_APC_PME_CTL1 = 0xF2
REG_APC_PME_CTL2 = 0xF4

CTL1_LAST = 0x20      # distinguishes "last state" from "stay off"
CTL2_ON = 0x20        # power on when AC returns
CTL2_DEFER = 0x40     # hand the decision to the chipset

# policy -> (CTL1 bits, CTL2 bits), within the masks below
POLICIES = {
    "on":   (0,         CTL2_ON),
    "off":  (0,         CTL2_ON | CTL2_DEFER),
    "last": (CTL1_LAST, CTL2_ON | CTL2_DEFER),
}
CTL1_MASK = CTL1_LAST
CTL2_MASK = CTL2_ON | CTL2_DEFER


class SuperIO:
    """Configuration-mode session; always exits config mode on close."""

    def __enter__(self):
        self.fd = os.open("/dev/port", os.O_RDWR)
        for b in ENTER_KEY:
            self.outb(INDEX, b)
        return self

    def __exit__(self, *exc):
        self.write(REG_CONFIG_CTRL, EXIT_VALUE)
        os.close(self.fd)

    # /dev/port maps file offset to I/O port number
    def outb(self, port, value):
        os.pwrite(self.fd, bytes([value]), port)

    def inb(self, port):
        return os.pread(self.fd, 1, port)[0]

    def read(self, reg):
        self.outb(INDEX, reg)
        return self.inb(DATA)

    def write(self, reg, value):
        self.outb(INDEX, reg)
        self.outb(DATA, value)

    def modify(self, reg, mask, bits):
        self.write(reg, (self.read(reg) & ~mask & 0xFF) | bits)


def current_policy(sio):
    state = (sio.read(REG_APC_PME_CTL1) & CTL1_MASK,
             sio.read(REG_APC_PME_CTL2) & CTL2_MASK)
    for name, bits in POLICIES.items():
        if bits == state:
            return name
    return "unknown (ctl1=0x%02x ctl2=0x%02x)" % state


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd != "status" and cmd not in POLICIES:
        sys.exit(__doc__.strip().splitlines()[-1])
    if os.geteuid() != 0:
        sys.exit("run as root")

    with SuperIO() as sio:
        chip = sio.read(REG_CHIP_ID[0]) << 8 | sio.read(REG_CHIP_ID[1])
        if chip != CHIP_ID:
            sys.exit("unexpected Super I/O chip id %04x; aborting" % chip)

        sio.write(REG_LDN, LDN_ENV_CTRL)
        if cmd in POLICIES:
            ctl1, ctl2 = POLICIES[cmd]
            sio.modify(REG_APC_PME_CTL1, CTL1_MASK, ctl1)
            sio.modify(REG_APC_PME_CTL2, CTL2_MASK, ctl2)
        print(current_policy(sio))


if __name__ == "__main__":
    main()
