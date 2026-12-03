#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

for tool in clang gcc cargo rustc cmake make; do
  if command -v "$tool" >/dev/null; then
    echo "Found build tool in the runtime image: $tool" >&2
    exit 1
  fi
done

archive=${1:?expected the path to the Termux CI ZIP}
work=$(mktemp -d)
ui_pid=
cleanup() {
  if [[ -n "$ui_pid" ]]; then
    kill "$ui_pid" 2>/dev/null || true
    wait "$ui_pid" 2>/dev/null || true
  fi
  rm -rf -- "$work"
}
trap cleanup EXIT

python -c 'import platform, sys; assert sys.platform == "android" and platform.machine() == "aarch64"; print(sys.version)'
unzip -q "$archive" -d "$work"
cd "$work/biliTickerBuy"
test -x ./biliTickerBuy
test -x ./update.sh
test -f main.py
test -f requirements.txt
test ! -e .venv
compgen -G 'wheelhouse/*.whl' >/dev/null
for live_module in cptoken task/buy_helpers.py util/h2client/ja_h2_client.py util/request/TokenUtil.py util/proxy/ProxyState.py; do
  test ! -e "$live_module"
done

export GRADIO_ANALYTICS_ENABLED=False HF_HUB_OFFLINE=1 BROWSER=/data/data/com.termux/files/usr/bin/true PYTHONUNBUFFERED=1
./biliTickerBuy --help
py="$PWD/.venv/bin/python"
"$py" -m pip check

if ./biliTickerBuy buy >"$work/buy.log" 2>&1; then
  echo "The offline CLI unexpectedly accepted a purchase command" >&2
  exit 1
fi
grep -F '已停止' "$work/buy.log"

"$py" - <<'PY'
import socket

from termux_ci_guard import RiskStop
from interface import execution, managed_runner
from task import buy

for entrypoint in (buy.buy_stream, execution.start_managed_buy, managed_runner.main):
    try:
        entrypoint(None)
    except RiskStop as exc:
        assert "已停止" in str(exc), str(exc)
    else:
        raise AssertionError(f"Offline execution entrypoint returned: {entrypoint.__name__}")

with socket.socket() as probe:
    probe.settimeout(2)
    try:
        probe.connect(("192.0.2.1", 443))
    except PermissionError as exc:
        assert "回环" in str(exc), str(exc)
    else:
        raise AssertionError("Application guard did not reject a non-loopback connection")

print("Offline execution and external networking were refused")
PY

./biliTickerBuy ui --server-name 127.0.0.1 --port 7860 >"$work/ui.log" 2>&1 &
ui_pid=$!

if ! "$py" - "$ui_pid" <<'PY'
import os
import socket
import sys
import time
from urllib.request import urlopen

pid = int(sys.argv[1])
deadline = time.monotonic() + 120
while time.monotonic() < deadline:
    os.kill(pid, 0)
    try:
        with socket.create_connection(("127.0.0.1", 7860), timeout=1):
            break
    except OSError:
        time.sleep(1)
else:
    sys.exit("Timed out waiting for the UI to listen")

# Give Gradio's own startup probe priority over the first external page render.
time.sleep(4)
with urlopen("http://127.0.0.1:7860/", timeout=20) as response:
    page = response.read()
    if response.status != 200 or b"<gradio-app" not in page:
        sys.exit("Expected a successful response containing the Gradio app")
    print(f"Termux ARM64 local UI: HTTP {response.status}, {len(page)} bytes")
PY
then
  cat "$work/ui.log" >&2
  exit 1
fi
