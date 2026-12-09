#!/bin/sh
# Build the Linux package: dist/release/BraxDeviceToolkit-x86_64.AppImage.
# PyInstaller makes a one-folder app with Python, PySide6 (Qt, LGPL) and the toolkit; appimagetool wraps it.
# SP Flash Tool, platform-tools and OS images are not bundled: the Setup screen installs them.
set -eu
here=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
python=${PYTHON:-python3}
out=${1:-"$here/dist"}
TOOL_VERSION=1.9.0
TOOL_SHA256=46fdd785094c7f6e545b61afcfb0f3d98d8eab243f644b4b17698c01d06083d1
TOOL_URL="https://github.com/AppImage/appimagetool/releases/download/$TOOL_VERSION/appimagetool-x86_64.AppImage"

mkdir -p "$out"
out=$(cd "$out" && pwd)
venv="$out/build-venv"
[ -x "$venv/bin/python" ] || "$python" -m venv "$venv"
"$venv/bin/python" -m pip install --quiet --upgrade pip
"$venv/bin/python" -m pip install --quiet -r "$here/requirements-build.txt"

rm -rf "$out/licenses" "$out/BraxDeviceToolkit" "$out/AppDir"
"$venv/bin/python" "$here/tools/collect_licenses.py" "$out/licenses" linux

QT_API=pyside6 "$venv/bin/python" -m PyInstaller --noconfirm --windowed --onedir --name BraxDeviceToolkit \
    --collect-all webview --hidden-import webview.platforms.qt --hidden-import qtpy \
    --hidden-import PySide6.QtWebEngineWidgets --hidden-import PySide6.QtWebEngineCore --hidden-import PySide6.QtWebChannel \
    --hidden-import PySide6.QtNetwork \
    --exclude-module tkinter --exclude-module PyQt5 --exclude-module PyQt6 --exclude-module PySide2 \
    --paths "$here" \
    --add-data "$here/brax_snwriter/assets:brax_snwriter/assets" \
    --add-data "$here/brax_snwriter/app/web:brax_snwriter/app/web" \
    --add-data "$here/capabilities.json:." \
    --add-data "$here/linux/70-brax3.rules:linux" \
    --add-data "$out/licenses:licenses" \
    --distpath "$out" --workpath "$out/build" --specpath "$out" \
    "$here/repair_app.py"

app="$out/AppDir"
mkdir -p "$app"
cp -a "$out/BraxDeviceToolkit/." "$app/"
# These must come from the PC the package runs on: its graphics drivers are loaded into the same
# process and need their own versions. A copy from the build machine stops the window from opening
# ("Could not initialize GLX") on a PC with newer drivers.
for lib in libstdc++.so.6 libgcc_s.so.1 libgbm.so.1 libX11.so.6 libX11-xcb.so.1 libxcb-glx.so.0; do
    rm -f "$app/_internal/$lib"
done
for file in README.md LINUX.md LICENSE THIRD_PARTY_NOTICES.md; do cp "$here/$file" "$app/"; done
cp "$here/brax_snwriter/assets/app-icon.png" "$app/brax-device-toolkit.png"
cat > "$app/brax-device-toolkit.desktop" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name=Brax Device Toolkit
Comment=Back up, install and rescue a BraX3 phone
Exec=BraxDeviceToolkit
Icon=brax-device-toolkit
Categories=Utility;
Terminal=false
DESKTOP
cat > "$app/AppRun" <<'APPRUN'
#!/bin/sh
here=$(dirname "$(readlink -f "$0")")
exec "$here/BraxDeviceToolkit" "$@"
APPRUN
chmod +x "$app/AppRun"

tool="$out/appimagetool-$TOOL_VERSION-x86_64.AppImage"
if [ ! -f "$tool" ]; then
    curl -fsSL -o "$tool.part" "$TOOL_URL"
    mv "$tool.part" "$tool"
fi
echo "$TOOL_SHA256  $tool" | sha256sum -c - >/dev/null || { echo "appimagetool checksum does not match"; exit 1; }
chmod +x "$tool"

mkdir -p "$out/release"
target="$out/release/BraxDeviceToolkit-x86_64.AppImage"
ARCH=x86_64 "$tool" --appimage-extract-and-run --no-appstream "$app" "$target"
(cd "$out/release" && sha256sum BraxDeviceToolkit-x86_64.AppImage > SHA256SUMS.txt)
echo "Built: $target"
