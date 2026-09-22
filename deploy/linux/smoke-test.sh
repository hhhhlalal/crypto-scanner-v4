#!/usr/bin/env bash
# Destructive to this fresh fixture installation only: run on disposable CI VMs.
set -euo pipefail
[[ ${SCANNER_DISPOSABLE_CI:-} == yes ]] || { echo 'Disposable CI only'; exit 1; }
[[ $EUID -eq 0 ]] || exit 1
unit=crypto-scanner.service
python=/opt/crypto-scanner/current/.venv/bin/python
cli=/opt/crypto-scanner/current/ops/service.py
! systemctl is-active --quiet "$unit"
! systemctl is-enabled --quiet "$unit"
runuser -u crypto-scanner -- "$python" "$cli" preflight
[[ ! -e /var/lib/crypto-scanner/data/learning.db ]]
# A second installer invocation must refuse without touching existing config/data.
before=$(sha256sum /etc/crypto-scanner/scanner.env)
if bash /opt/crypto-scanner/current/deploy/linux/install.sh "$1"; then exit 1; fi
[[ "$before" == "$(sha256sum /etc/crypto-scanner/scanner.env)" ]]
install -d /etc/systemd/system/crypto-scanner.service.d
cat > /etc/systemd/system/crypto-scanner.service.d/ci.conf <<'EOF'
[Service]
ExecStart=
ExecStart=/opt/crypto-scanner/current/.venv/bin/python /opt/crypto-scanner/current/tests/service_worker_fixture.py
RestartSec=1
EOF
cleanup() {
    systemctl stop "$unit"
    rm -f /etc/systemd/system/crypto-scanner.service.d/ci.conf
    systemctl daemon-reload
}
trap cleanup EXIT
systemctl daemon-reload
systemctl start "$unit"
wait_healthy() {
    for attempt in {1..30}; do
        if runuser -u crypto-scanner -- "$python" "$cli" status; then return; fi
        sleep 1
    done
    journalctl --namespace=crypto-scanner -u "$unit" --no-pager -n 50
    return 1
}
wait_healthy
old_pid=$(systemctl show -p MainPID --value "$unit")
systemctl kill --signal=SIGKILL --kill-whom=main "$unit"
for attempt in {1..30}; do
    new_pid=$(systemctl show -p MainPID --value "$unit")
    if [[ "$new_pid" != 0 && "$new_pid" != "$old_pid" ]]; then break; fi
    sleep 1
done
[[ "$new_pid" != 0 && "$new_pid" != "$old_pid" ]]
wait_healthy
runuser -u crypto-scanner -- "$python" "$cli" status --sample-seconds 1
systemctl stop "$unit"
if runuser -u crypto-scanner -- "$python" "$cli" status; then exit 1; fi
[[ -d /var/lib/crypto-scanner/models ]]
echo 'Installer, explicit stop, automatic crash restart and persistent directories passed.'
