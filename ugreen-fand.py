#!/usr/bin/env python3
"""Temperature-driven fan control daemon using Linux hwmon sysfs.

Every hwmon temperature input whose chip has a profile is mapped onto the
PWM range; the hottest sensor relative to its own profile sets the fan.
"""

import argparse
import glob
import logging
import os
import signal
import sys
import time

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

HWMON_ROOT = "/sys/class/hwmon"

# hwmon chip names that may provide the controlled fan
FAN_CHIP_NAMES = ("it8613", "it8622")
PWM_CHANNEL = 3

# PWM range used while under control; the floor must keep the fan spinning
PWM_MIN = 50
PWM_MAX = 255

# PWM written when no temperature can be read or something goes wrong
PWM_FAILSAFE = 255

# (temperature for PWM_MIN, temperature for PWM_MAX) in °C, per chip name.
# Chips without an entry use DEFAULT_PROFILE; None means ignore them.
SENSOR_PROFILES = {
    "coretemp": (55, 85),
    "drivetemp": (35, 48),
    "nvme": (50, 60),
}
DEFAULT_PROFILE = None

# Readings outside this range (°C) are discarded as invalid
VALID_TEMP_RANGE = (-20, 120)

INTERVAL = 10          # seconds between updates
RAMP_DOWN_STEP = 10    # largest PWM decrease per update; increases are immediate

# ---------------------------------------------------------------------------

log = logging.getLogger("ugreen-fand")

# Set from the command line
DRY_RUN = False


def read(path):
    with open(path) as f:
        return f.read().strip()


def write(path, value):
    if DRY_RUN:
        log.debug("dry run: %s <- %s", path, value)
        return
    with open(path, "w") as f:
        f.write(str(value))


def scan_hwmon():
    """Yield (directory, chip name) for every hwmon device."""
    for d in sorted(glob.glob(os.path.join(HWMON_ROOT, "hwmon*"))):
        try:
            yield d, read(os.path.join(d, "name"))
        except OSError:
            continue


def device_id(hwmon_dir):
    """Short identifier of the underlying device, for log messages."""
    try:
        return os.path.basename(os.path.realpath(os.path.join(hwmon_dir, "device")))
    except OSError:
        return os.path.basename(hwmon_dir)


def find_fan():
    for d, name in scan_hwmon():
        if name in FAN_CHIP_NAMES and os.path.exists(os.path.join(d, f"pwm{PWM_CHANNEL}")):
            return d
    return None


def collect_demands():
    """Return (fraction, source, temperature) for every usable temp input."""
    demands = []
    for d, name in scan_hwmon():
        profile = SENSOR_PROFILES.get(name, DEFAULT_PROFILE)
        if profile is None:
            continue
        t_min, t_max = profile
        for inp in sorted(glob.glob(os.path.join(d, "temp*_input"))):
            base = inp[: -len("_input")]
            try:
                label = read(base + "_label")
            except OSError:
                label = os.path.basename(base)
            source = f"{name}[{device_id(d)}]/{label}"
            try:
                temp = int(read(inp)) / 1000
            except (OSError, ValueError) as e:
                log.debug("skipping %s: %s", source, e)
                continue
            if not VALID_TEMP_RANGE[0] <= temp <= VALID_TEMP_RANGE[1]:
                log.debug("skipping %s: implausible %.1f°C", source, temp)
                continue
            frac = (temp - t_min) / (t_max - t_min)
            demands.append((min(max(frac, 0.0), 1.0), source, temp))
            log.debug("%s %.02f", source, temp)
    return demands


class Fan:
    def __init__(self):
        self.dir = None
        self.original_enable = None
        self.pwm = None

    def path(self, suffix=""):
        return os.path.join(self.dir, f"pwm{PWM_CHANNEL}{suffix}")

    def attach(self, hwmon_dir):
        for suffix in ("", "_enable"):
            p = os.path.join(hwmon_dir, f"pwm{PWM_CHANNEL}{suffix}")
            if not DRY_RUN and not os.access(p, os.W_OK):
                raise PermissionError(f"no write access to {p}")
        self.dir = hwmon_dir
        if self.original_enable is None:
            self.original_enable = read(self.path("_enable"))
        log.info("controlling %s (pwm%d)", hwmon_dir, PWM_CHANNEL)

    def set(self, pwm):
        # Re-assert manual mode in case the chip or driver reverted it
        if read(self.path("_enable")) != "1":
            write(self.path("_enable"), 1)
        write(self.path(), pwm)
        self.pwm = pwm

    def restore(self):
        if self.dir is None or self.original_enable is None:
            return
        try:
            if self.original_enable == "1":
                write(self.path(), PWM_FAILSAFE)
            else:
                write(self.path("_enable"), self.original_enable)
            log.info("restored pwm%d control mode", PWM_CHANNEL)
        except OSError as e:
            log.error("failed to restore fan state: %s", e)


def target_pwm(demands, current):
    if not demands:
        log.warning("no usable temperature sensors, using failsafe")
        return PWM_FAILSAFE, None
    frac, source, temp = max(demands)
    target = round(PWM_MIN + frac * (PWM_MAX - PWM_MIN))
    if current is not None and target < current:
        target = max(target, current - RAMP_DOWN_STEP)
    return target, (source, temp)


def parse_args(argv):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("-n", "--dry-run", action="store_true",
                   help="log decisions without writing to the fan")
    p.add_argument("-l", "--log-level", default="INFO", type=str.upper,
                   choices=("DEBUG", "INFO", "WARNING", "ERROR"),
                   help="logging verbosity (default: %(default)s)")
    return p.parse_args(argv)


def main(argv=None):
    global DRY_RUN
    args = parse_args(argv)
    DRY_RUN = args.dry_run
    logging.basicConfig(level=args.log_level, format="%(levelname)s %(message)s")

    def on_signal(signum, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    fan = Fan()
    try:
        while True:
            try:
                # Rescan each cycle: hwmon numbering changes on module reloads
                fan_dir = find_fan()
                if fan_dir is None:
                    log.warning("fan controller not found")
                    fan.dir = None
                else:
                    if fan_dir != fan.dir:
                        fan.attach(fan_dir)
                    target, why = target_pwm(collect_demands(), fan.pwm)
                    if target != fan.pwm:
                        if why:
                            log.info("pwm %s -> %d (%s at %.1f°C)", fan.pwm, target, *why)
                        else:
                            log.info("pwm %s -> %d", fan.pwm, target)
                    fan.set(target)
            except PermissionError as e:
                # Exit so the service manager restarts us and reapplies permissions
                log.error("%s; exiting", e)
                return 1
            except OSError as e:
                log.error("fan update failed: %s", e)
                try:
                    if fan.dir:
                        fan.set(PWM_FAILSAFE)
                except OSError:
                    fan.dir = None
            time.sleep(INTERVAL)
    finally:
        fan.restore()


if __name__ == "__main__":
    sys.exit(main())
