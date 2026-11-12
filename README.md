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

You also need the watchdog package:

```
apt install watchdog
```

## Hardware monitoring

The IT8613 chip manages hardware monitoring, but there isn't a direct driver.
Arguably trying to have one is a bad plan, as you run the risk of talking to the hardware at the same time as the BIOS.

If you're feeling brave, you can at least enable some reads by forcing the driver to load:

```
cat <<EOF > /etc/modules-load.d/ugreen-hwmon.conf
it87
EOF

cat <<EOF > /etc/modprobe.d/ugreen-hwmon.conf
# The IT8613 is roughly like an 8622, so long as you're just reading temps/fan speed
options it87 force_id=0x8622
EOF
```

## Buttons

### Power

A regular ACPI power button.

### Reset pin

Originally supported by `ug_gpio_btn`, which polled the GPIO controller directly.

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

### Tamper switch under hatch

Unknown, maye superIO chip?

## LEDs

```
cat <<EOF > /etc/modules-load.d/ugreen-i2c.conf
# Make I2C busses available to userspace
i2c-dev
EOF
```

The LEDs are, in order power / netdev / disk1 / disk2:

```
./ugreen_leds_cli power -on -color 255 255 0
./ugreen_leds_cli netdev -on -color 0 255 0
./ugreen_leds_cli disk1 -on -color 0 0 255
./ugreen_leds_cli disk2 -on -color 255 0 255
```

The kernel module can be installed with:

```
wget https://github.com/miskcoo/ugreen_leds_controller/releases/download/v0.3/led-ugreen-dkms_0.3_amd64.deb
apt install dkms linux-headers-amd64
dpkg -i led-ugreen-dkms_0.3_amd64.deb
apt-get --fix-broken install
```

A pared down setup since I'm not that interested in all the stuff the utils module can do:

```
curl https://raw.githubusercontent.com/miskcoo/ugreen_leds_controller/20d158da863c56b15efdc925277465da91d36f6a/scripts/ugreen-probe-leds > /usr/local/sbin/ugreen-probe-leds
chmod a+x /usr/local/sbin/ugreen-probe-leds

cat <<EOF > /usr/local/sbin/ugreen-init-leds
#!/bin/sh
set -eu

/usr/local/sbin/ugreen-init-leds

echo 255 > /sys/class/leds/power/brightness
echo "20 255 20" > /sys/class/leds/power/color

echo 0 > /sys/class/leds/disk1/brightness
echo 0 > /sys/class/leds/disk2/brightness
echo 0 > /sys/class/leds/netdev/brightness
EOF
chmod a+x /usr/local/sbin/ugreen-init-leds

cat <<EOF > /etc/systemd/system/ugreen-init-leds.service
[Unit]
Description=Init UGREEN LEDs
After=systemd-modules-load.service
Requires=systemd-modules-load.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/ugreen-init-leds
RemainAfterExit=true
StandardOutput=journal

[Install]
WantedBy=multi-user.target
EOF
systemctl enable ugreen-init-leds
```

## Serial port

The serial port is on J1, an unpopulated 0.1" surface-mount header. The pins are, from the little arrow:

    |>  TX /  RX / GND

The serial port shows up at ``/dev/ttyS0``.

### Enabling a getty using systemd

```
systemctl enable getty@ttyS0
systemctl start getty@ttyS0
```

### Enabling serial console in GRUB

Add the following to ``/etc/default/grub``:

```
GRUB_CMDLINE_LINUX_DEFAULT="console=ttyS0,115200"
GRUB_SERIAL_COMMAND="serial --unit=0 --speed=115200"
GRUB_TERMINAL_INPUT="console serial"
GRUB_TERMINAL_OUTPUT="gfxterm serial"
```

## I2C expansion port (RTC?)

On J5 (seems) to be an I2C expansion. The pins are, from the little arrow:

    |>  VCC / GND / CLK / DAT / RST

I manage to burn a trace out by shorting VCC, I didn't want a real time clock anyway.
