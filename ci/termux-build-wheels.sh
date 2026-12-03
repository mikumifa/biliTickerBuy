#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

build_dir=$(mktemp -d)
trap 'rm -rf "$build_dir"' EXIT
wheel_dir=/work/wheels
mkdir -p "$wheel_dir" "$build_dir/tools"

python -m venv --system-site-packages --without-pip "$build_dir/venv"
py="$build_dir/venv/bin/python"
export ANDROID_API_LEVEL
ANDROID_API_LEVEL=$("$py" -c 'import sys; print(sys.getandroidapilevel())')
export CARGO_BUILD_JOBS=3
export PIP_DISABLE_PIP_VERSION_CHECK=1

# Seed only the Rust build backend. Its published Android wheel avoids
# bootstrapping maturin from Rust sources in each isolated PEP 517 build.
maturin=maturin-1.16.0-py3-none-android_24_arm64_v8a.whl
"$py" -m pip download --no-deps -d "$build_dir/tools" \
    "https://github.com/tur-pypi-dists/python3-maturin/releases/download/v1.16.0/$maturin#sha256=10d504d2ed4c3ab51a384c7ca209fb6381cec9915c8efc10d4e85c73551e3d41"
export PIP_FIND_LINKS="$build_dir/tools"

# Resolve against the same Termux packages as the clean runtime. Asking pip
# wheel to resolve the top-level requirements directly would rebuild NumPy.
"$py" -m pip install --dry-run --report "$build_dir/plan.json" -r /src/requirements.txt
"$py" - "$build_dir/plan.json" > "$build_dir/inputs.txt" <<'PY'
import json
import sys
from pathlib import Path

for entry in json.loads(Path(sys.argv[1]).read_text())["install"]:
    download = entry["download_info"]
    digest = download["archive_info"]["hashes"]["sha256"]
    print(f"{download['url']}#sha256={digest}")
PY
"$py" -m pip wheel --no-deps --wheel-dir "$wheel_dir" -r "$build_dir/inputs.txt"
