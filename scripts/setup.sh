#!/bin/bash
# Points a working NOCA at the NOCA UI. Run it on the computer that runs NOCA, after `pip install`.
# Usage: scripts/setup.sh <sandbox name>
set -euo pipefail
SANDBOX="${1:?Usage: setup.sh <sandbox name>  (see: noca sandbox list)}"
ROUTER="$HOME/.noca/router.yaml"
TAP="http://127.0.0.1:${NOCA_UI_TAP_PORT:-8766}"
export NOCA_UI_TAP_KEY
NOCA_UI_TAP_KEY="$(noca-ui --tap-key)"

if [ -f "$ROUTER" ]; then
  cp -p "$ROUTER" "$ROUTER.before-noca-ui.$(date +%s)"
  echo "Kept a copy of your model routes next to $ROUTER"
fi

echo "== model calls go through the NOCA UI"
noca router provider create --name noca-ui --type local --base-url "$TAP" --api-key-env NOCA_UI_TAP_KEY 2>/dev/null ||
  noca router provider update noca-ui --type local --base-url "$TAP" --api-key-env NOCA_UI_TAP_KEY
for alias in noca/planning noca/general; do
  noca router route remove "$alias" >/dev/null 2>&1 || true
  noca router route add --alias "$alias" --provider noca-ui --model chosen-in-noca-ui --timeout 600
done

echo "== the sandbox streams replies, and waits up to 10 minutes for one"
OPENSHELL="$(ls -t "$HOME"/.noca/openshell/v*/*/openshell | head -1)"
"$OPENSHELL" sandbox exec -n "$SANDBOX" -- python3 -c '
import pathlib, re
p = pathlib.Path("/app/config/config.toml"); s = p.read_text()
if "stream = true" not in s:
    s = re.sub(r"(model = \"noca/(?:general|planning)\")", r"\1\nstream = true", s)
s = re.sub(r"request_timeout_seconds = \d+", "request_timeout_seconds = 600", s)
p.write_text(s)' </dev/null

echo "== restarting NOCA's router"
noca router stop >/dev/null 2>&1 || true
noca router start
echo
echo "Done. Start the page with: noca-ui"
echo "Then open the link from:   noca-ui --link"
echo "and set the model, the sandbox ($SANDBOX) and the VM under Settings."
