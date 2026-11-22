#!/bin/sh
set -eu

mkdir -p /etc/sysusers.d
cat <<'EOF' > /etc/sysusers.d/ugreen-fand.conf
g fanctl -
EOF
systemd-sysusers

cp $(dirname "$0")/ugreen-fand.py /usr/local/sbin/ugreen-fand.py

cat <<'EOF' > /etc/systemd/system/ugreen-fand.service
[Unit]
Description=NAS fan control
After=systemd-modules-load.service

[Service]
# Runs as root ("+" prefix) to grant the fanctl group write access to the PWM controls
ExecStartPre=+/usr/sbin/modprobe drivetemp
ExecStartPre=+/bin/sh -c 'for d in /sys/class/hwmon/hwmon*; do case "$$(cat $$d/name)" in it8613|it8622) chgrp fanctl $$d/pwm3 $$d/pwm3_enable && chmod g+w $$d/pwm3 $$d/pwm3_enable ;; esac; done'
ExecStart=/usr/bin/python3 /usr/local/sbin/ugreen-fand.py
Restart=on-failure
RestartSec=5s

DynamicUser=yes
SupplementaryGroups=fanctl

# Hardening; /sys must stay writable, so ProtectKernelTunables is not used
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateNetwork=yes
RestrictAddressFamilies=AF_UNIX
CapabilityBoundingSet=
SystemCallFilter=@system-service

[Install]
WantedBy=multi-user.target
EOF
systemctl enable ugreen-fand.service
systemctl restart ugreen-fand.service
