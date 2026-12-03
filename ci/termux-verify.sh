#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

for tool in clang gcc cargo rustc cmake make; do
  if command -v "$tool" >/dev/null; then
    echo "Found build tool in the runtime image: $tool" >&2
    exit 1
  fi
done

work=$(mktemp -d)
wheel_dir=${1:-/work/wheels}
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
python -m venv --system-site-packages --without-pip "$work/venv"
py="$work/venv/bin/python"
export PIP_DISABLE_PIP_VERSION_CHECK=1
"$py" -m pip install --no-index --only-binary=:all: --find-links="$wheel_dir" -r /src/requirements.txt
"$py" -m pip check

# The app stores its configuration, logs and temporary files next to main.py.
mkdir "$work/app"
cd /src
cp -R app_cmd assets cptoken interface tab task util main.py app_update.py app_version.py pyproject.toml "$work/app/"
cd "$work/app"
export GRADIO_ANALYTICS_ENABLED=False HF_HUB_OFFLINE=1 BROWSER=/data/data/com.termux/files/usr/bin/true PYTHONUNBUFFERED=1
"$py" main.py --help
"$py" main.py ui --server-name 127.0.0.1 --port 7860 >"$work/ui.log" 2>&1 &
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
