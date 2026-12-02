#!/usr/bin/python3
"""Standalone controller for the LEDs on UGREEN NAS devices (e.g. DXP2800).

Python port of cli/i2c.cpp and cli/ugreen_leds.cpp from
https://github.com/miskcoo/ugreen_leds_controller. Talks to the LED MCU
through the Linux i2c-dev interface. Needs dbus-python (python3-dbus).
Requires i2c-dev to be loaded and write access to the bus's /dev/i2c-* node.
"""

import ctypes
import fcntl
import os
import signal
import sys
import time
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import Optional, Sequence

import dbus

# Constants from <linux/i2c-dev.h> and <linux/i2c.h>
I2C_SLAVE = 0x0703
I2C_SLAVE_FORCE = 0x0706
I2C_SMBUS = 0x0720
I2C_SMBUS_READ = 1
I2C_SMBUS_WRITE = 0
I2C_SMBUS_BYTE_DATA = 2
I2C_SMBUS_I2C_BLOCK_DATA = 8
I2C_SMBUS_BLOCK_MAX = 32


class _I2cSmbusData(ctypes.Union):
    # Block layout: length byte, up to BLOCK_MAX payload bytes, one spare for PEC
    _fields_ = [
        ("byte", ctypes.c_uint8),
        ("word", ctypes.c_uint16),
        ("block", ctypes.c_uint8 * (I2C_SMBUS_BLOCK_MAX + 2)),
    ]


class _I2cSmbusIoctlData(ctypes.Structure):
    _fields_ = [
        ("read_write", ctypes.c_uint8),
        ("command", ctypes.c_uint8),
        ("size", ctypes.c_uint32),
        ("data", ctypes.POINTER(_I2cSmbusData)),
    ]


class I2CDevice:
    """Minimal SMBus access to a single i2c slave via /dev/i2c-N."""

    def __init__(self, path: str, addr: int, force: bool = False):
        self.path = path
        self.addr = addr
        self._fd: Optional[int] = os.open(path, os.O_RDWR)
        try:
            # FORCE lets us talk to the chip even if a kernel driver
            # (e.g. led-ugreen) has already claimed the address.
            fcntl.ioctl(self._fd, I2C_SLAVE_FORCE if force else I2C_SLAVE, addr)
        except OSError:
            self.close()
            raise

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __del__(self):
        self.close()

    def _smbus(self, read_write: int, command: int, size: int,
               data: _I2cSmbusData) -> None:
        if self._fd is None:
            raise OSError("i2c device is closed")
        args = _I2cSmbusIoctlData(read_write=read_write, command=command,
                                  size=size, data=ctypes.pointer(data))
        fcntl.ioctl(self._fd, I2C_SMBUS, args)

    def read_block_data(self, command: int, length: int) -> bytes:
        if not 0 < length <= I2C_SMBUS_BLOCK_MAX:
            raise ValueError(f"block length must be 1..{I2C_SMBUS_BLOCK_MAX}")
        data = _I2cSmbusData()
        data.block[0] = length
        self._smbus(I2C_SMBUS_READ, command, I2C_SMBUS_I2C_BLOCK_DATA, data)
        return bytes(data.block[1:length + 1])

    def write_block_data(self, command: int, payload: Sequence[int]) -> None:
        payload = bytes(payload)[:I2C_SMBUS_BLOCK_MAX]
        data = _I2cSmbusData()
        data.block[0] = len(payload)
        for i, b in enumerate(payload):
            data.block[i + 1] = b
        self._smbus(I2C_SMBUS_WRITE, command, I2C_SMBUS_I2C_BLOCK_DATA, data)

    def read_byte_data(self, command: int) -> int:
        data = _I2cSmbusData()
        self._smbus(I2C_SMBUS_READ, command, I2C_SMBUS_BYTE_DATA, data)
        return data.byte


class OpMode(IntEnum):
    OFF = 0
    ON = 1
    BLINK = 2
    BREATH = 3


class Led(IntEnum):
    POWER = 0
    NETDEV = 1
    DISK1 = 2
    DISK2 = 3
    DISK3 = 4
    DISK4 = 5
    DISK5 = 6
    DISK6 = 7
    DISK7 = 8
    DISK8 = 9


@dataclass
class LedStatus:
    op_mode: OpMode
    brightness: int
    color: tuple  # (r, g, b)
    t_on: int     # ms
    t_off: int    # ms


class UgreenLeds:
    """Interface to the UGREEN LED controller MCU."""

    I2C_ADDR = 0x3A
    ADAPTER_NAME_PREFIX = "SMBus I801 adapter"
    SYSFS_I2C_DEV = Path("/sys/class/i2c-dev")

    # Command bytes for _change_status
    _CMD_BRIGHTNESS = 0x01
    _CMD_RGB = 0x02
    _CMD_ONOFF = 0x03
    _CMD_BLINK = 0x04
    _CMD_BREATH = 0x05

    # Registers
    _REG_LAST_RESULT = 0x80
    _REG_STATUS_BASE = 0x81
    _STATUS_LEN = 0x0B

    # Write pacing/retry timings (seconds), taken from the reference driver
    _WRITE_RETRIES = 5
    _PRE_WRITE_DELAY = 0.001
    _RESULT_DELAY = 0.002
    _RETRY_DELAY = 0.03

    def __init__(self, device: Optional[str] = None, force: bool = False):
        """Open the controller, auto-detecting the i2c bus if not given."""
        if device is None:
            device = self.find_device()
            if device is None:
                raise FileNotFoundError(
                    f"no i2c adapter named '{self.ADAPTER_NAME_PREFIX}*' found "
                    f"under {self.SYSFS_I2C_DEV} (is i2c-dev loaded?)")
        self._i2c = I2CDevice(device, self.I2C_ADDR, force=force)
        # Led -> {"mode"/"colour"/"brightness": last value written}
        self._cache: dict = {}

    @classmethod
    def find_device(cls) -> Optional[str]:
        """Return the /dev/i2c-N path of the Intel I801 SMBus adapter."""
        if not cls.SYSFS_I2C_DEV.is_dir():
            return None
        for entry in sorted(cls.SYSFS_I2C_DEV.iterdir()):
            try:
                name = (entry / "device" / "name").read_text().splitlines()[0]
            except (OSError, IndexError):
                continue
            if name.startswith(cls.ADAPTER_NAME_PREFIX):
                return f"/dev/{entry.name}"
        return None

    def close(self) -> None:
        self._i2c.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # --- checksum helpers -------------------------------------------------
    # The checksum is a plain byte sum, stored big-endian in the last 2 bytes.

    @staticmethod
    def _checksum(data: Sequence[int]) -> int:
        return sum(data) & 0xFFFF

    @classmethod
    def _verify_checksum(cls, data: bytes) -> bool:
        if len(data) < 2:
            return False
        s = sum(data[:-2])
        return s != 0 and s == ((data[-2] << 8) | data[-1])

    # --- protocol ---------------------------------------------------------

    def get_status(self, led: Led) -> Optional[LedStatus]:
        """Read an LED's state, or None if it is absent / reply is invalid."""
        led = Led(led)
        try:
            raw = self._i2c.read_block_data(self._REG_STATUS_BASE + led,
                                            self._STATUS_LEN)
        except OSError:
            return None
        if len(raw) != self._STATUS_LEN or not self._verify_checksum(raw):
            return None
        try:
            mode = OpMode(raw[0])
        except ValueError:
            return None
        t_period = (raw[5] << 8) | raw[6]
        t_on = (raw[7] << 8) | raw[8]
        return LedStatus(op_mode=mode, brightness=raw[1],
                         color=(raw[2], raw[3], raw[4]),
                         t_on=t_on, t_off=t_period - t_on)

    def _change_status(self, led: Led, command: int,
                       params: Sequence[int] = ()) -> None:
        led = Led(led)
        params = list(params) + [0] * (4 - len(params))
        if len(params) != 4 or any(not 0 <= p <= 0xFF for p in params):
            raise ValueError("expected up to 4 byte-sized parameters")
        packet = [0x00, 0xA0, 0x01, 0x00, 0x00, command, *params]
        s = self._checksum(packet)
        packet += [(s >> 8) & 0xFF, s & 0xFF]
        # The checksum is computed with a zero first byte, which is then
        # replaced by the LED id.
        packet[0] = int(led)

        # The MCU drops commands sent too close together, so pace writes
        # and confirm each via the last-result register, retrying on
        # failure (mirrors the kernel module's robust path).
        last_err: Optional[OSError] = None
        for attempt in range(self._WRITE_RETRIES):
            time.sleep(self._PRE_WRITE_DELAY if attempt == 0
                       else self._RETRY_DELAY)
            try:
                self._i2c.write_block_data(int(led), packet)
                time.sleep(self._RESULT_DELAY)
                if self.is_last_modification_successful():
                    return
            except OSError as e:
                last_err = e
        raise OSError(f"LED {led.name}: command 0x{command:02x} not "
                      f"acknowledged after {self._WRITE_RETRIES} attempts"
                      + (f" ({last_err})" if last_err else ""))

    # --- cached setters -----------------------------------------------------
    # Colour, brightness and mode are independent on the controller, so each
    # is cached per LED and only written when it changes. A failed write
    # drops its entry, so the next call re-sends it.

    def _cached_change(self, led: Led, key: str, value, command: int,
                       params: Sequence[int]) -> None:
        entry = self._cache.setdefault(Led(led), {})
        if entry.get(key) == value:
            return
        entry.pop(key, None)
        self._change_status(led, command, params)
        entry[key] = value

    def invalidate(self, led: Optional[Led] = None) -> None:
        """Forget cached state so the next writes are sent unconditionally."""
        if led is None:
            self._cache.clear()
        else:
            self._cache.pop(Led(led), None)

    def set_onoff(self, led: Led, on: bool) -> None:
        mode = (OpMode.ON,) if on else (OpMode.OFF,)
        self._cached_change(led, "mode", mode, self._CMD_ONOFF,
                            [1 if on else 0])

    def set_rgb(self, led: Led, r: int, g: int, b: int) -> None:
        self._cached_change(led, "colour", (r, g, b), self._CMD_RGB,
                            [r, g, b])

    def set_brightness(self, led: Led, brightness: int) -> None:
        self._cached_change(led, "brightness", brightness,
                            self._CMD_BRIGHTNESS, [brightness])

    def _set_blink_or_breath(self, mode: OpMode, command: int, led: Led,
                             t_on: int, t_off: int) -> None:
        period = (t_on + t_off) & 0xFFFF
        t_on &= 0xFFFF
        self._cached_change(led, "mode", (mode, t_on, t_off), command,
                            [period >> 8, period & 0xFF,
                             t_on >> 8, t_on & 0xFF])

    def set_blink(self, led: Led, t_on: int, t_off: int) -> None:
        self._set_blink_or_breath(OpMode.BLINK, self._CMD_BLINK, led,
                                  t_on, t_off)

    def set_breath(self, led: Led, t_on: int, t_off: int) -> None:
        self._set_blink_or_breath(OpMode.BREATH, self._CMD_BREATH, led,
                                  t_on, t_off)

    def is_last_modification_successful(self) -> bool:
        return self._i2c.read_byte_data(self._REG_LAST_RESULT) == 1

    def set_solid(self, led: Led, rgb: tuple, brightness: int = 255) -> None:
        """Switch an LED on with a fixed colour and brightness."""
        self.set_rgb(led, *rgb)
        self.set_brightness(led, brightness)
        self.set_onoff(led, True)


SYS_BLOCK = Path("/sys/block")


def block_devices() -> list:
    """Return (name, sysfs device path parts) for each whole-disk device.

    /sys/block entries are symlinks into /sys/devices, so the link target
    shows which bus and port the disk hangs off. Reading the link is a
    single syscall, unlike fully resolving it.
    """
    try:
        names = sorted(os.listdir(SYS_BLOCK))
    except OSError:
        return []
    devices = []
    for name in names:
        try:
            target = os.readlink(SYS_BLOCK / name)
        except OSError:
            continue
        devices.append((name, tuple(target.split("/"))))
    return devices


def find_ata_disks(port: str, devices: list) -> tuple:
    """Return the block device (e.g. ('sda',)) on an ATA port, if any."""
    for name, parts in devices:
        # Match whole path components so ata1 doesn't match ata10.
        if port in parts:
            return (name,)
    return ()


def _has_media(name: str) -> bool:
    # Card readers with no card inserted expose a zero-sized disk.
    try:
        return int((SYS_BLOCK / name / "size").read_text()) > 0
    except (OSError, ValueError):
        return False


def find_usb_disks(devices: list) -> tuple:
    """Return all USB-attached block devices that have media present."""
    return tuple(
        name for name, parts in devices
        # Root hubs appear in the path as usbN.
        if any(p.startswith("usb") and p[3:].isdigit() for p in parts)
        and _has_media(name))


SYS_CLASS_BLOCK = Path("/sys/class/block")
PROC_MOUNTS = Path("/proc/self/mounts")


def mounted_disks() -> set:
    """Return names of whole disks with a directly mounted partition.

    Filesystems on LVM, LUKS or md RAID are not traced back to a disk.
    """
    disks = set()
    try:
        lines = PROC_MOUNTS.read_text().splitlines()
    except OSError:
        return disks
    for line in lines:
        source = line.split(" ", 1)[0]
        if not source.startswith("/dev/"):
            continue
        # Sources may be symlinks such as /dev/disk/by-uuid/*.
        name = os.path.basename(os.path.realpath(source))
        node = SYS_CLASS_BLOCK / name
        if (node / "partition").exists():
            # A partition's sysfs node sits inside its disk's directory.
            disks.add(node.resolve().parent.name)
        elif node.exists():
            disks.add(name)
    return disks


GREEN = (0, 255, 0)
ORANGE = (255, 100, 0)
RED = (255, 0, 0)

# (LED, label, finder returning the bay's disks). NETDEV is repurposed
# as a USB storage indicator.
BAYS = [
    (Led.DISK1, "ata1", lambda devs: find_ata_disks("ata1", devs)),
    (Led.DISK2, "ata2", lambda devs: find_ata_disks("ata2", devs)),
    (Led.NETDEV, "usb", find_usb_disks),
]

POLL_INTERVAL = 0.2      # s between stat reads
IDLE_HOLDOFF = 0.5       # s without I/O before returning to solid
RESCAN_INTERVAL = 2.0    # s between disk presence/mount checks
SYSTEM_STATE_INTERVAL = 2.0  # s between systemd state checks
OPEN_TIMEOUT = 30.0      # s to keep retrying the controller at startup
OPEN_RETRY = 0.5         # s between those retries
BLINK_ON_MS = 100
BLINK_OFF_MS = 100


class SystemdState:
    """Reads systemd's overall state (running, degraded, ...) over D-Bus.

    Keeps one connection open between queries. It's dropped on any error
    and reopened on the next query, which covers D-Bus not being up yet
    early in boot, stopping before us at shutdown, or being restarted.
    """

    def __init__(self):
        self._bus = None
        self._props = None

    def query(self) -> tuple:
        """Return (state, None), or (None, error) if it can't be read."""
        try:
            if self._props is None:
                self._connect()
            state = self._props.Get("org.freedesktop.systemd1.Manager",
                                    "SystemState", timeout=5)
            return str(state), None
        except dbus.DBusException as e:
            self.close()
            return None, e.get_dbus_message() or str(e)

    def _connect(self) -> None:
        # A private connection, as the shared one defaults to exiting the
        # process when D-Bus goes away, which would happen mid-shutdown.
        bus = dbus.SystemBus(private=True)
        bus.set_exit_on_disconnect(False)
        self._bus = bus
        manager = bus.get_object("org.freedesktop.systemd1",
                                 "/org/freedesktop/systemd1",
                                 introspect=False)
        self._props = dbus.Interface(manager,
                                     "org.freedesktop.DBus.Properties")

    def close(self) -> None:
        if self._bus is not None:
            self._bus.close()
        self._bus = None
        self._props = None


BREATH_ON_MS = 1000
BREATH_OFF_MS = 1000

# systemd state -> (colour, breathe) for the power LED. "stopping" is also
# left on the LED when the daemon exits; "up" is used for any other state.
STATE_LOOKS = {
    "initializing": (GREEN, True),
    "starting": (GREEN, True),
    "degraded": (ORANGE, False),
    "maintenance": (RED, False),
    "stopping": (ORANGE, True),
    "up": (GREEN, False),
}


class PowerLed:
    """Drives the power LED's colour and mode from systemd's state."""

    def __init__(self, leds: UgreenLeds):
        self.leds = leds
        self.systemd = SystemdState()
        self.wanted: Optional[tuple] = None
        self.state: Optional[str] = None
        self.query_failed = False

    def update_from_systemd(self) -> None:
        state, error = self.systemd.query()
        if state is None:
            # Log once per outage rather than every query.
            if not self.query_failed:
                print(f"POWER: cannot query systemd state: {error}",
                      file=sys.stderr, flush=True)
            self.query_failed = True
            # Keep the current look; before any state is known we're
            # most likely early in boot.
            state = self.state or "starting"
        else:
            if self.query_failed:
                print("POWER: systemd state query working again", flush=True)
            self.query_failed = False
        self.state = state
        self.set(*STATE_LOOKS.get(state, STATE_LOOKS["up"]))

    def refresh(self) -> None:
        """Re-apply the wanted look; a no-op unless a write had failed."""
        if self.wanted is not None:
            self.set(*self.wanted)

    def set(self, colour: tuple, breathe: bool = False) -> None:
        self.wanted = (colour, breathe)
        try:
            self.leds.set_brightness(Led.POWER, 255)
            self.leds.set_rgb(Led.POWER, *colour)
            if breathe:
                self.leds.set_breath(Led.POWER, BREATH_ON_MS, BREATH_OFF_MS)
            else:
                self.leds.set_onoff(Led.POWER, True)
        except OSError as e:
            print(f"POWER: {e}", file=sys.stderr, flush=True)


class DiskState(IntEnum):
    ABSENT = 0
    IDLE = 1
    ACTIVE = 2


class DiskLed:
    """Tracks one drive bay and drives its LED.

    A bay may hold several disks (e.g. multiple USB sticks); the LED
    reflects them together. Colour shows whether any is mounted;
    blinking shows I/O seen in /sys/block/<disk>/stat.
    """

    def __init__(self, leds: UgreenLeds, led: Led, label: str, finder):
        self.leds = leds
        self.led = led
        self.label = label
        self.finder = finder
        self.disks: tuple = ()
        # Stat files are kept open and re-read in place, which is cheaper
        # than reopening them every poll.
        self.stat_fds: list = []
        self.mounted = False
        self.last_stat: Optional[bytes] = None
        self.last_io = 0.0

    def rescan(self, mounted: set, devices: list) -> None:
        disks = self.finder(devices)
        if disks != self.disks:
            names = ", ".join(f"/dev/{d}" for d in disks) or "no disk"
            print(f"{self.led.name}: {self.label} -> {names}", flush=True)
            self.disks = disks
            self._reopen_stats()
        is_mounted = any(d in mounted for d in disks)
        if disks and is_mounted != self.mounted:
            print(f"{self.led.name}: {self.label} "
                  f"{'mounted' if is_mounted else 'unmounted'}", flush=True)
        self.mounted = is_mounted

    def _reopen_stats(self) -> None:
        self.close()
        for disk in self.disks:
            try:
                self.stat_fds.append(os.open(SYS_BLOCK / disk / "stat",
                                             os.O_RDONLY))
            except OSError:
                pass
        self.last_stat = None

    def close(self) -> None:
        for fd in self.stat_fds:
            os.close(fd)
        self.stat_fds = []

    def _read_stat(self) -> Optional[bytes]:
        stats = []
        for fd in self.stat_fds:
            try:
                # Reading from offset 0 regenerates the sysfs contents.
                stats.append(os.pread(fd, 4096, 0))
            except OSError:
                # Disk vanished; the next rescan records and logs it.
                pass
        return b"".join(stats) if stats else None

    def poll(self, now: float) -> None:
        stat = self._read_stat()
        if stat is None:
            state = DiskState.ABSENT
        else:
            # Only a change between two reads counts as I/O, so the first
            # read after (re)discovery doesn't trigger a blink.
            if self.last_stat is not None and stat != self.last_stat:
                self.last_io = now
            self.last_stat = stat
            busy = now - self.last_io < IDLE_HOLDOFF
            state = DiskState.ACTIVE if busy else DiskState.IDLE
        self.apply(state)

    def apply(self, state: DiskState) -> None:
        # Called every poll; the controller cache turns repeats into no-ops
        # and re-sends anything whose last write failed.
        try:
            if state == DiskState.ABSENT:
                self.leds.set_onoff(self.led, False)
                return
            self.leds.set_brightness(self.led, 255)
            self.leds.set_rgb(self.led, *(ORANGE if self.mounted else GREEN))
            if state == DiskState.ACTIVE:
                self.leds.set_blink(self.led, BLINK_ON_MS, BLINK_OFF_MS)
            else:
                self.leds.set_onoff(self.led, True)
        except OSError as e:
            print(f"{self.led.name}: i2c write failed: {e}", file=sys.stderr,
                  flush=True)


def open_controller(should_run) -> Optional[UgreenLeds]:
    """Open the controller, waiting for its device node to become usable.

    Early in boot the node may not exist yet, or udev may not yet have
    applied its group permissions.
    """
    deadline = time.monotonic() + OPEN_TIMEOUT
    while True:
        try:
            return UgreenLeds()
        except OSError as e:
            if not should_run():
                return None
            if time.monotonic() >= deadline:
                print(f"ugreen_leds: cannot open LED controller: {e}",
                      file=sys.stderr, flush=True)
                return None
        time.sleep(OPEN_RETRY)


def main() -> int:
    running = True

    def stop(signum, frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    leds = open_controller(lambda: running)
    if leds is None:
        return 0 if not running else 1

    with leds:
        power = PowerLed(leds)
        bays = [DiskLed(leds, led, label, finder)
                for led, label, finder in BAYS]

        try:
            next_poll = next_rescan = next_state = time.monotonic()
            while running:
                now = time.monotonic()
                if now >= next_state:
                    power.update_from_systemd()
                    next_state = now + SYSTEM_STATE_INTERVAL
                if now >= next_rescan:
                    power.refresh()
                    mounted = mounted_disks()
                    devices = block_devices()
                    for bay in bays:
                        bay.rescan(mounted, devices)
                    next_rescan = now + RESCAN_INTERVAL
                for bay in bays:
                    bay.poll(now)

                # Fixed-rate schedule; skip ahead if we fell behind.
                next_poll += POLL_INTERVAL
                delay = next_poll - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                else:
                    next_poll = time.monotonic()
        finally:
            # Runs on crashes too, so a dead daemon is visible.
            for bay in bays:
                bay.apply(DiskState.ABSENT)
                bay.close()
            power.set(*STATE_LOOKS["stopping"])
            power.systemd.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
