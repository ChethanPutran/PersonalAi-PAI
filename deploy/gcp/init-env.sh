#!/usr/bin/env bash
# Creates .env from .env.example with fresh random secrets. Refuses to overwrite an existing .env.
set -euo pipefail
cd "$(dirname "$0")"
[ -e .env ] && { echo ".env already exists; not touching it." >&2; exit 1; }
command -v openssl >/dev/null || { echo "openssl is required" >&2; exit 1; }
umask 077
jwt=$(openssl rand -hex 32)
enc=$(openssl rand -base64 32)
# '|' as the sed delimiter: base64 can contain '/'. Neither value contains '|' or '&'.
sed -e "s|^SECURITY__JWT_SECRET=.*|SECURITY__JWT_SECRET=${jwt}|" \
    -e "s|^SECURITY__ENCRYPTION_KEY=.*|SECURITY__ENCRYPTION_KEY=${enc}|" \
    .env.example > .env
chmod 600 .env
echo "Wrote .env (mode 600). Now edit it: set PAI_DOMAIN and LLM_PROVIDERS__AIROUTER__API_KEY."
echo "Keep a private copy of the two SECURITY__ values: losing them can make stored data unreadable."
