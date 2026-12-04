#!/usr/bin/env bash
# One-time server setup for personal-finance-mcp on Ubuntu 24.04 or 26.04, or Oracle Linux 9 (systemd >= 250).
# Run as root from the unpacked code in /opt/personal-finance-mcp:  sudo bash deploy/setup.sh
# Safe to re-run after updating the code. It does not start the service; docs/REMOTE.md says when.
set -euo pipefail

APP=/opt/personal-finance-mcp
USER_NAME=pfmcp
UV_VERSION=0.13.5

if [[ $EUID -ne 0 ]]; then echo "run as root (sudo)" >&2; exit 1; fi
if [[ "$(cd "$(dirname "$0")/.." && pwd)" != "$APP" ]]; then
    echo "unpack the code to $APP first (see docs/REMOTE.md)" >&2; exit 1
fi
systemd_version=$(systemctl --version | awk 'NR==1 {print $2}')
if (( systemd_version < 250 )); then
    echo "systemd $systemd_version is too old: LoadCredentialEncrypted= needs 250+ (Ubuntu 24.04 or 26.04, Oracle Linux 9)" >&2
    exit 1
fi

echo "== packages"
if command -v apt-get >/dev/null; then
    apt-get update -q
    # the release's own python3: 3.12 on Ubuntu 24.04, 3.14 on 26.04 (pyproject.toml allows 3.12 to 3.14)
    DEBIAN_FRONTEND=noninteractive apt-get install -yq python3 python3-venv ca-certificates
    PYTHON=python3
    command -v curl >/dev/null || DEBIAN_FRONTEND=noninteractive apt-get install -yq curl
elif command -v dnf >/dev/null; then
    dnf install -y python3.12 ca-certificates  # EL9's python3 is 3.9, too old
    PYTHON=python3.12
    # EL9 ships curl-minimal, which conflicts with the curl package; either one is fine
    command -v curl >/dev/null || dnf install -y curl
else
    echo "unsupported distribution (need apt-get or dnf)" >&2; exit 1
fi

echo "== service user"
if ! id "$USER_NAME" >/dev/null 2>&1; then
    useradd --system --home-dir /var/lib/personal-finance-mcp --no-create-home --shell /usr/sbin/nologin "$USER_NAME"
fi

echo "== uv $UV_VERSION"
# Pinned SHA-256 of uv-<triple>.tar.gz for UV_VERSION, checked instead of a .sha256 file from the same server (which
# would prove nothing). Change UV_VERSION and these together, with hashes verified out of band. Setup stops if the
# hash for this machine's CPU is missing or malformed.
UV_SHA256_X86_64="f68d291c75783122dad58ab77def0e13f3233f358731db5d6d7e8715603b928f"   # 0.13.5, verified on the VM
UV_SHA256_AARCH64="4bb69cf95ed13f23713bb7bc09f241896ea0c75b7c557e615a20604b82f9c403"  # 0.13.5, same source, not run on hardware
if ! command -v uv >/dev/null || [[ "$(uv --version | awk '{print $2}')" != "$UV_VERSION" ]]; then
    case "$(uname -m)" in
        x86_64) triple=x86_64-unknown-linux-gnu; UV_SHA256="${UV_SHA256:-$UV_SHA256_X86_64}" ;;
        aarch64) triple=aarch64-unknown-linux-gnu; UV_SHA256="${UV_SHA256:-$UV_SHA256_AARCH64}" ;;
        *) echo "unsupported CPU $(uname -m)" >&2; exit 1 ;;
    esac
    if [[ ! "${UV_SHA256:-}" =~ ^[0-9a-f]{64}$ ]]; then
        echo "UV_SHA256 for $triple is not set: verify the uv $UV_VERSION hash out of band and set it (see setup.sh)" >&2
        exit 1
    fi
    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"' EXIT
    base="https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$triple.tar.gz"
    curl -fLsS -o "$tmp/uv.tar.gz" "$base"
    echo "$UV_SHA256  $tmp/uv.tar.gz" | sha256sum -c -
    tar -xzf "$tmp/uv.tar.gz" -C "$tmp"
    install -m 0755 "$tmp/uv-$triple/uv" "$tmp/uv-$triple/uvx" /usr/local/bin/
    rm -rf "$tmp"
    trap - EXIT
fi

echo "== dependencies (locked)"
cd "$APP"
# only-system: use the distribution's Python, never a downloaded interpreter. After a release upgrade changes the
# Python version, re-running this rebuilds .venv for the new interpreter.
UV_PYTHON_PREFERENCE=only-system UV_PROJECT_ENVIRONMENT="$APP/.venv" uv sync --frozen --no-dev --python "$PYTHON"
chown -R root:root "$APP"
chmod -R go-w "$APP"

echo "== settings"
install -d -m 0750 -o root -g "$USER_NAME" /etc/personal-finance-mcp
if [[ ! -f /etc/personal-finance-mcp/env ]]; then
    install -m 0640 -o root -g "$USER_NAME" deploy/env.example /etc/personal-finance-mcp/env
    echo "   created /etc/personal-finance-mcp/env: edit PUBLIC_URL, GITHUB_CLIENT_ID, GITHUB_ALLOWED_USER_ID"
fi
install -d -m 0700 /etc/credstore.encrypted/personal-finance-mcp

echo "== unit and admin wrapper"
install -m 0644 deploy/personal-finance-mcp.service /etc/systemd/system/personal-finance-mcp.service
install -m 0755 deploy/pfmcp /usr/local/bin/pfmcp
# daily link check; the timer is enabled by hand once the alert email is stored (docs/REMOTE.md, step 9)
install -m 0644 deploy/personal-finance-mcp-alert.service /etc/systemd/system/personal-finance-mcp-alert.service
install -m 0644 deploy/personal-finance-mcp-alert.timer /etc/systemd/system/personal-finance-mcp-alert.timer
systemctl daemon-reload

echo "Done. Next: store the credentials (docs/REMOTE.md, step 6), then: sudo systemctl enable --now personal-finance-mcp"
