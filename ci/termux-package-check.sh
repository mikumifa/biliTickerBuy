#!/usr/bin/env bash
set -euo pipefail

wheel_dir=$(realpath "${1:?missing wheel directory}")
output_dir=${2:?missing output directory}
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT

mkdir -p "$output_dir"
archive=$(realpath "$output_dir")/biliTickerBuy_android_termux_arm64_ci.zip
app="$stage/biliTickerBuy"
mkdir "$app"
git archive HEAD -- app_cmd cptoken interface tab task util \
    assets/style.css assets/icon.ico assets/icon.icns assets/fail_messages.json \
    main.py app_version.py app_update.py __init__.py pyproject.toml requirements.txt LICENSE |
    tar -x -C "$app"
python3 ci/termux-stage-check.py "$app"

mkdir "$app/wheelhouse"
cp "$wheel_dir"/*.whl "$app/wheelhouse/"
cat > "$app/update.sh" <<'SH'
#!/system/bin/sh
echo '这是离线 CI 验证包。请从对应的 Actions 运行下载新版测试包。'
SH
cat > "$app/README-Termux.txt" <<'DOC'
ARM64 Termux 离线界面验证包

将 ZIP 解压到 Termux 主目录中的新目录，进入 biliTickerBuy 目录并运行：
  ./biliTickerBuy ui

首次启动会使用 pkg 补齐缺少的系统运行库，这一步需要访问 Termux 软件源。
随后启动器从包内 wheels 安装 Python 依赖。打开手机浏览器访问终端显示的
127.0.0.1 地址。要测试新构建，请下载对应运行的 ZIP 并解压到新目录。
此包仅用于验证 ARM64 Termux 的安装、启动和本地界面。
DOC
cat > "$app/biliTickerBuy" <<'SH'
#!/system/bin/sh
set -eu
app=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
venv="$app/.venv"
if [ ! -x "$venv/bin/python" ] || [ ! -f "$venv/.deps-ready" ]; then
    runtime_packages="python-pip python-numpy python-pandas python-cryptography python-brotli libjpeg-turbo"
    for package in $runtime_packages; do
        if [ "$(dpkg-query -W -f='${Status}' "$package" 2>/dev/null)" != "install ok installed" ]; then
            pkg install -y $runtime_packages
            break
        fi
    done
    python3 -m venv --system-site-packages --without-pip "$venv"
    "$venv/bin/python" -m pip --isolated install --no-index --only-binary=:all: \
        --find-links "$app/wheelhouse" -r "$app/requirements.txt"
    touch "$venv/.deps-ready"
fi
[ "${1-}" != "--install-deps" ] || exit 0
exec "$venv/bin/python" "$app/main.py" "$@"
SH
chmod 755 "$app/biliTickerBuy" "$app/update.sh"

(cd "$stage" && zip -q -r test.zip biliTickerBuy)
unzip -tq "$stage/test.zip"
mv "$stage/test.zip" "$archive"
(cd "$output_dir" && sha256sum "$(basename "$archive")" | tee "$(basename "$archive").sha256")
