#!/bin/sh
# Install the UGREEN LED daemon as a systemd service running under an
# nobody, with access to the LED controller's i2c bus.
set -eu

NAME=ugreen-ledd
SRC="$(dirname "$0")/$NAME.py"
BIN=/usr/local/sbin/$NAME.py
UNIT=/etc/systemd/system/$NAME.service
# Created, along with its udev rule for /dev/i2c-*, by Debian's packaging.
GROUP=i2c

if [ "$(id -u)" -ne 0 ]; then
    echo "$0: must be run as root" >&2
    exit 1
fi
if [ ! -f "$SRC" ]; then
    echo "$0: $SRC not found" >&2
    exit 1
fi

MODPROBE=$(command -v modprobe) || { echo "$0: modprobe not found" >&2; exit 1; }

# Warn about anything else that drives the same controller.
if grep -q '^led_ugreen ' /proc/modules 2>/dev/null; then
    echo "warning: led-ugreen kernel module is loaded and will conflict" >&2
fi
for svc in ugreen-diskiomon ugreen-netdevmon-multi ugreen-power-led; do
    if systemctl is-enabled --quiet "$svc" 2>/dev/null; then
        echo "warning: $svc.service is enabled and will conflict" >&2
    fi
done

MISSING=
for pkg in python3-dbus python3-smbus2; do
    if ! dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null \
            | grep -q 'install ok installed'; then
        MISSING="$MISSING $pkg"
    fi
done
if [ -n "$MISSING" ]; then
    echo "Installing$MISSING"
    # Word splitting of the package list is intended.
    # shellcheck disable=SC2086
    apt-get install -y $MISSING
fi

echo "Installing $BIN"
install -D -m 0755 "$SRC" "$BIN"

echo "Writing $UNIT"
cat > "$UNIT" <<EOF
[Unit]
Description=UGREEN NAS LED daemon
# Run as an early-boot service: start just after local filesystems and
# udev are up, before sysinit.target. Ordinary services are ordered after
# sysinit.target, so at shutdown they all stop before this one does.
DefaultDependencies=no
After=local-fs.target systemd-udevd.service
Before=sysinit.target shutdown.target
Conflicts=shutdown.target

[Service]
Type=simple
# '+' runs this with full privileges despite User=. The daemon itself
# waits for udev to apply the device node's group.
ExecStartPre=+$MODPROBE i2c-dev
ExecStart=$BIN
Restart=on-failure
RestartSec=5

# nobody rather than DynamicUser=: dbus-daemon drops connections from
# dynamic users, so the daemon's systemctl query fails. See
# https://lists.freedesktop.org/archives/systemd-devel/2024-March/050127.html
User=nobody
Group=nogroup
SupplementaryGroups=$GROUP

# Sandboxing: only the i2c character devices are reachable. The first
# group is what DynamicUser= would otherwise imply, minus RemoveIPC=,
# which would also remove IPC objects of other processes running as nobody.
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
RestrictSUIDSGID=yes
DevicePolicy=closed
DeviceAllow=char-i2c rw
CapabilityBoundingSet=
NoNewPrivileges=yes
PrivateNetwork=yes
RestrictAddressFamilies=AF_UNIX
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
ProtectHostname=yes
ProtectClock=yes
LockPersonality=yes
RestrictRealtime=yes
RestrictNamespaces=yes

[Install]
WantedBy=sysinit.target
EOF

systemctl daemon-reload
# reenable drops links from any earlier install target.
systemctl reenable "$NAME.service"
systemctl restart "$NAME.service"
echo "Done. Check status with: systemctl status $NAME"
