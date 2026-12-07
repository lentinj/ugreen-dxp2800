# Debian on the UGreen DXP2800

Some notes on supporting the hardware on mainline Linux / Debian.

## BIOS

Enter with Ctrl-F12. Other keys seem to be disabled.

Disable watchdog before installing Debian, otherwise the system will reboot after a few minutes.

Secure Boot starts off disabled, and trying to enable got the BIOS locked in an odd state, resetting to defaults got it back out.

## Re-enabling watchdog

By default Linux loads the ``iTCO_wdt`` module, but the BIOS uses the watchdog in the IT8613.

Disable the former and load the appropriate driver:

```
cat <<EOF > /etc/modules-load.d/ugreen-watchdog.conf
it87_wdt
EOF

cat <<EOF > /etc/modprobe.d/ugreen-watchdog.conf
blacklist iTCO_wdt
EOF
```

Then configure systemd to use the watchdog:

```
cat <<EOF >> /etc/systemd/system.conf
WatchdogDevice=/dev/watchdog0
RuntimeWatchdogSec=60
RebootWatchdogSec=10min
EOF
```

## Serial port

The serial port is on J1, an unpopulated 0.1" surface-mount header underneath the RAM hatch. The pins are, from the little arrow:

    |>  TX /  RX / GND

Note: You can reinstate the header, but when connected the hatch won't close.
Soldering an adaptor may make for a neater job.

The serial port shows up at ``/dev/ttyS0``.

### Enabling a getty using systemd

```
systemctl enable serial-getty@ttyS0.service
systemctl start serial-getty@ttyS0.service
```

### Enabling serial console in GRUB

Add the following to ``/etc/default/grub``:

```
GRUB_CMDLINE_LINUX_DEFAULT="console=ttyS0,115200"
GRUB_SERIAL_COMMAND="serial --unit=0 --speed=115200"
GRUB_TERMINAL_INPUT="console serial"
GRUB_TERMINAL_OUTPUT="gfxterm serial"
```

### Enabling a UEFI shell over serial

First, install the shell:

```
apt install efi-shell-x64
update-grub
```

Build `TerminalDxe.inf`:

```
git clone https://github.com/tianocore/edk2
cd edk2
git submodule --init update
make -C BaseTools
. edksetup.sh BaseTools
. edksetup.sh
build -t GCC -a X64 -p MdeModulePkg/MdeModulePkg.dsc
build -t GCC -a X64 -b RELEASE \
  -p MdeModulePkg/MdeModulePkg.dsc \
  -m MdeModulePkg/Universal/Console/TerminalDxe/TerminalDxe.inf \
  --pcd gEfiMdePkgTokenSpaceGuid.PcdDefaultTerminalType=4
```

Copy to the EFI partition and load on startup:

```
cp ./Build/MdeModule/RELEASE_GCC/X64/TerminalDxe.efi /boot/efi/TerminalDxe.efi
cat <<EOF > /boot/efi/startup.nsh
load fs1:\TerminalDxe.efi
connect -r
mode 80 25
EOF
```

## Hardware monitoring

The IT8613 chip manages hardware monitoring:

```
cat <<EOF > /etc/modules-load.d/ugreen-hwmon.conf
it87
# NB: creates a hwmon device for all hard drives
drivetemp
EOF

cat <<EOF > /etc/modprobe.d/ugreen-hwmon.conf
# The IT8613 is roughly like an 8622, so long as you're just reading temps/fan speed
# NB: Kernel 7.4 onwards supports IT8613E, so this won't be necessary at some point
options it87 force_id=0x8622
EOF
```

You can now monitor temperatures via. sysfs:

```
$ grep -E . /sys/class/hwmon/hwmon2/{name,temp*_input}
/sys/class/hwmon/hwmon2/name:it8622
/sys/class/hwmon/hwmon2/temp1_input:24000
/sys/class/hwmon/hwmon2/temp2_input:14000
/sys/class/hwmon/hwmon2/temp3_input:21000
/sys/class/hwmon/hwmon2/temp4_input:-13000
```

### Fan speed control

By default the fan speed is automatically managed, based on the CPU temperature.
We need to manually control it based on HDD temp.
In the repo is a fan control daemon that checks temps for NVMe drives, SATA drives & CPU
and sets fan speed based on the hottest:

```
ugreen-fand.install.sh
```

The fan can also be controlled manually via. sysfs:

```
# Manual control
echo 1 > /sys/class/hwmon/hwmon2/pwm3_enable

# Full speed ahead
echo 255 > /sys/class/hwmon/hwmon2/pwm3

# Return to automatic control
echo 2 > /sys/class/hwmon/hwmon2/pwm3_enable
```

The Ugreen module `ug_it86x-sio.ko` read fan speeds, as well as setting power-on AC state, see `acpower.py`.

## Buttons

### Power

A regular ACPI power button.

### Reset pin

Compiling `btn_restart/btn_restart.asl` will add it as a `KEY_RESTART`, managed by systemd-logind:

```sh
iasl btn_restart/btn_restart.asl
mkdir -p /var/lib/acpi-override/
cp btn_restart/btn_restart.aml /var/lib/acpi-override/
# NB: Ideally we'd do "apt install acpi-override-initramfs" instead, but this does the same
cp btn_restart/acpi_override /etc/initramfs-tools/hooks/acpi_override
update-initramfs -k all -u
```

It's state can be seen without any extra driver (`0x44000102` for released, `0x44000100` for pressed):

```sh
# grep GPPC_D_17 /sys/kernel/debug/pinctrl/INTC1057:00/pins
pin 136 (GPPC_D_17) 209:INTC1057:00 GPIO 0x44000102 0x00000051 0x00000000 [LOCKED full, ACPI]
```

Note that the firmware disables all interrupts for this pin, and this configuration is locked at this point.
So we have to use polling to enable the key.

The Ugreen module `ug_gpio_btn` polled the GPIO controller directly,
it also managed `GPPC_F_16`, probably the power button.

## LEDs

The LEDs on the front are driven by a custom I2C controller.

The repository includes a pure-python userland daemon/driver that sets the LEDs:

* Power: Systemd status (green - started, orange/red - degraded, blinking - starting/stopping)
* LAN: USB disk status (green - unmounted, orange - mounted, blinking - activity)
* Disk 1/2: HDD status (green - unmounted, orange - mounted, blinking - activity)

Install it with:

```
./ugreen-ledd.install.sh
```

It's based on the work in https://github.com/miskcoo/ugreen_leds_controller, which is more generic than the one here.

## Speaker

There's a PC speaker which can be beeped with the `beep` command.
It doesn't seem capable of varying the pitch, just duration:

```
beep -l 100
```

The Ugreen module `ug_sataio_beep` manages this normally, but beyond some helpers for rapid fire beeps doesn't do anything `beep` can't do.

## SATA bay enable / disable

The `ugreen-eject` script will, given "ata1" (left) or "ata2" (right)...

* Attempt to unmount the drive if mounted
* Power drive down
* Wait for it to be removed & re-inserted
* Power drive back up again

```
install -D -m 0755 "ugreen-eject" "/usr/local/sbin/ugreen-eject"
```

Drive status can be read/set with GPIO pins:

```sh
# 299/active --> ata1 inserted
# 300/active --> ata2 inserted
gpioget -c 0 --as-is 299 300

# Power off ata1
gpioset -t 0 -l -c 0 205=0

# Power off ata2
gpioset -t 0 -l -c 0 206=0
```

The Ugreen module `ug_sataio_beep` manages this normally.

## I2C expansion port (RTC?)

On J5 (seems) to be an I2C expansion. The pins are, from the little arrow:

    |>  VCC / GND / CLK / DAT / RST

I manage to burn a trace out by shorting VCC, I didn't want a real time clock anyway.

## Unknown / TODOs

* Spring switch under hatch:
  * Not connected to IT8613's intrusion alarm
  * Pressing doesn't trigger any CPU GPIOs
