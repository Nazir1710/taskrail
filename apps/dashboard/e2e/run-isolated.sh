#!/bin/sh
# Run Chromium behind a loopback relay in a private Linux network namespace. The Playwright
# runner keeps its regular network and Docker access, so the failure scenarios still use real
# containers. The browser does not see host interface changes when those containers stop.
set -eu
cd "$(dirname "$0")/.."
umask 077

TASKRAIL_BROWSER_PORT=$(node --input-type=module -e '
const url = new URL(process.env.DASHBOARD_URL || "http://127.0.0.1:8080")
if (!["localhost", "127.0.0.1"].includes(url.hostname) ||
    !["http:", "https:"].includes(url.protocol)) {
  throw new Error("DASHBOARD_URL must be an HTTP(S) loopback address")
}
console.log(url.port || (url.protocol === "https:" ? 443 : 80))
')
TASKRAIL_BROWSER_EXECUTABLE=${TASKRAIL_BROWSER_EXECUTABLE:-$(node --input-type=module -e '
import { chromium } from "@playwright/test"
console.log(chromium.executablePath())
')}
test -x "$TASKRAIL_BROWSER_EXECUTABLE"
scratch=$(mktemp -d)
TASKRAIL_BROWSER_RELAY=$scratch/forward.sock
export TASKRAIL_BROWSER_PORT TASKRAIL_BROWSER_EXECUTABLE TASKRAIL_BROWSER_RELAY

socat "UNIX-LISTEN:$TASKRAIL_BROWSER_RELAY,fork" "TCP4:127.0.0.1:$TASKRAIL_BROWSER_PORT" &
relay=$!
cleanup() {
    kill "$relay" 2>/dev/null || true
    wait "$relay" 2>/dev/null || true
    rm -rf -- "$scratch"
}
trap cleanup EXIT

cat >"$scratch/browser" <<'SH'
#!/bin/sh
exec unshare -Urn sh -c '
    set -eu
    ip link set lo up
    address="TCP6-LISTEN:$TASKRAIL_BROWSER_PORT,ipv6only=0,reuseaddr,fork"
    socat "$address" "UNIX-CONNECT:$TASKRAIL_BROWSER_RELAY" &
    relay=$!
    trap "kill $relay 2>/dev/null || true" EXIT
    "$TASKRAIL_BROWSER_EXECUTABLE" "$@"
' browser "$@"
SH
chmod +x "$scratch/browser"
TASKRAIL_PLAYWRIGHT_EXECUTABLE="$scratch/browser" npm run e2e -- "$@"
