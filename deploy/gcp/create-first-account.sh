#!/usr/bin/env bash
# Creates your account from inside the container (localhost:8000), so it works while public registration is
# blocked in the Caddyfile. The first account becomes the admin. Usage: ./create-first-account.sh you@example.com
# The password is read without echo and sent on stdin, never put on a command line.
set -euo pipefail
cd "$(dirname "$0")"
email="${1:?usage: $0 you@example.com}"
read -r -s -p "Password (8-72 chars): " pw; echo
[ "${#pw}" -ge 8 ] && [ "${#pw}" -le 72 ] || { echo "Password must be 8-72 characters." >&2; exit 1; }
printf '%s\n%s\n' "$email" "$pw" | docker compose exec -T pai python -c '
import json, sys, urllib.request, urllib.error
email = sys.stdin.readline().rstrip("\n"); pw = sys.stdin.readline().rstrip("\n")
req = urllib.request.Request("http://localhost:8000/api/v1/auth/register",
    data=json.dumps({"email": email, "password": pw}).encode(),
    headers={"Content-Type": "application/json"})
try:
    r = urllib.request.urlopen(req, timeout=30); print("Account created (HTTP %d)." % r.status)
except urllib.error.HTTPError as e:
    print("Failed: HTTP %d %s" % (e.code, e.read().decode()[:300])); sys.exit(1)
'
