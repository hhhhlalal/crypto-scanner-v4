#!/usr/bin/env bash
# Initial installation only; never starts a scanner or overwrites an existing install.
set -euo pipefail
umask 027

die() { echo "ERROR: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "Run with sudo. Read docs/LINUX_DEPLOYMENT.md first."
[[ $(uname -s) == Linux ]] || die "Linux required"
case $(uname -m) in x86_64|aarch64) ;; *) die "Unsupported architecture" ;; esac
for tool in git python3 runuser systemctl systemd-analyze tar install flock; do
    command -v "$tool" >/dev/null || die "Missing $tool; install prerequisite packages"
done
[[ -d /run/systemd/system ]] || die "A running systemd host is required"
exec 9>/run/crypto-scanner-install.lock
flock -n 9 || die "Another installation is running"

source_dir=$(realpath "${1:-$(dirname "$0")/../..}")
git_source() { git -c safe.directory="$source_dir" -C "$source_dir" "$@"; }
git_source diff --quiet HEAD -- || die "Commit tracked changes before installation"
commit=$(git_source rev-parse HEAD)
release="/opt/crypto-scanner/releases/$commit"
[[ ! -e /opt/crypto-scanner/current && ! -L /opt/crypto-scanner/current ]] || die "Already installed; no changes made"
[[ ! -e /etc/systemd/system/crypto-scanner.service ]] || die "Service already exists"
[[ ! -e /etc/systemd/journald@crypto-scanner.conf ]] || die "Journal namespace config already exists"
[[ ! -e "$release" && ! -e /etc/crypto-scanner && ! -e /var/lib/crypto-scanner ]] || die "Existing deployment files; inspect before retrying"
# Never copy an accidentally committed credential file into a release.
if git_source ls-files --error-unmatch .env >/dev/null 2>&1; then
    die "Remove tracked .env from the checkout before deployment"
fi
if getent passwd crypto-scanner >/dev/null; then
    die "crypto-scanner user already exists; inspect previous installation before retrying"
fi
useradd --system --user-group --home-dir /var/lib/crypto-scanner --shell /usr/sbin/nologin crypto-scanner
install -d -m 0755 /opt/crypto-scanner /opt/crypto-scanner/releases
install -d -o crypto-scanner -g crypto-scanner -m 0750 "$release"
git_source archive HEAD | runuser -u crypto-scanner -- tar -x -C "$release"
[[ -f "$release/ops/service.py" ]] || die "Commit the deployment tools before installing"

# Package install executes as the service user, never as root.
runuser -u crypto-scanner -- python3 -m venv "$release/.venv"
runuser -u crypto-scanner -- "$release/.venv/bin/python" -m pip install --no-cache-dir --only-binary=:all: -r "$release/requirements.txt"
runuser -u crypto-scanner -- "$release/.venv/bin/python" -m pip check
runuser -u crypto-scanner -- "$release/.venv/bin/python" -m pip freeze > "$release/requirements.resolved.txt"
chown -R root:root "$release"
chmod -R go-w "$release"
chmod -R a+rX "$release"
install -d -o crypto-scanner -g crypto-scanner -m 0750 /var/lib/crypto-scanner
install -d -o crypto-scanner -g crypto-scanner -m 0750 /var/lib/crypto-scanner/data /var/lib/crypto-scanner/models /var/lib/crypto-scanner/logs
install -d -o root -g crypto-scanner -m 0750 /etc/crypto-scanner
install -o root -g crypto-scanner -m 0640 "$release/deploy/linux/scanner.env.example" /etc/crypto-scanner/scanner.env
ln -s "$release" /opt/crypto-scanner/current
install -m 0644 "$release/deploy/linux/crypto-scanner.service" /etc/systemd/system/crypto-scanner.service
install -m 0644 "$release/deploy/linux/journald-crypto-scanner.conf" /etc/systemd/journald@crypto-scanner.conf
systemd-analyze verify /etc/systemd/system/crypto-scanner.service
systemctl daemon-reload
echo "Installed $commit. Service is NOT started/enabled."
echo "Next: migrate data/models, edit /etc/crypto-scanner/scanner.env, run preflight, then enable --now."
