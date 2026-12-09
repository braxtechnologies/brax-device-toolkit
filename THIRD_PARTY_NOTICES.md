# Third-party components

Brax source code is covered by LICENSE. Dependencies retain their own licenses.
Packaged Windows builds include Python (PSF license), pyserial (BSD), pywebview
(BSD 3-Clause) and the packages it uses on Windows: pythonnet (MIT), clr_loader
(MIT), cffi (MIT), pycparser (BSD 3-Clause), bottle (MIT), proxy_tools (MIT) and
typing_extensions (PSF), plus truststore (MIT), which makes HTTPS downloads verify
certificates through the Windows certificate store. pywebview also carries Microsoft's WebView2 SDK DLLs
(see `licenses/webview2-NOTICE.txt`); the WebView2 runtime itself is part of
Windows and is not bundled. The PyInstaller bootloader is included under the GPL
with its distribution exception. Tcl/Tk is no longer bundled. Preserve the
notices supplied with these components. Their inclusion does not change the
license on Brax's code.

On Linux the app runs from a virtual environment created by `linux/setup.sh`, which
installs PySide6 (LGPL v3, with Qt and Qt WebEngine under LGPL v3) and QtPy (MIT)
from PyPI. The Linux package built by `linux/build-appimage.sh` (an AppImage) bundles
them: PySide6 and Qt are used unmodified under the LGPL v3, with the notice and licence
texts in `licenses/pyside6-qt-NOTICE.txt`, `licenses/LGPL-3.0.txt` and `licenses/GPL-3.0.txt`.

SP Flash Tool, Android platform-tools, USB drivers and OS images are external,
separately licensed software. They are not in this source repository or its current
release bundle. Obtain these components from their approved distributors and retain their
license notices. The MIT license for this project does not grant permission to
redistribute them.

The BraX3 download agent (`DA_BR.bin`), its `flash.xml`/`flash.xsd` and the MT6835
scatter file are bundled in `brax_snwriter/assets/spflash/brax3`, unchanged, for the
factory partitions backup. They belong to MediaTek and to the makers of the phone and
are not covered by the MIT license of this project; see
`brax_snwriter/assets/spflash/README.md` for their source and checksums.

Brax branding identifies this project; MIT does not grant trademark rights.

The app's web interface (`brax_snwriter/app/web`) bundles these files unmodified,
except where noted:
- Preact 10.24.3 and preact/hooks (MIT): `web/vendor/preact.mjs`, `web/vendor/hooks.mjs`.
  The hooks import of `preact` is rewritten to `./preact.mjs`, source-map comments are
  removed, and a version comment is added. Licence: `licenses/preact.txt`.
- htm 3.1.1 (Apache-2.0): `web/vendor/htm.mjs`, with a version comment added.
  Licence: `licenses/htm.txt`.
- Inter Tight 3.004 SemiBold (SIL OFL 1.1): `web/styles/fonts/InterTight-SemiBold.woff2`.
  Licence: `licenses/inter-tight-OFL.txt`.
- JetBrains Mono 2.304 Regular (SIL OFL 1.1): `web/styles/fonts/JetBrainsMono-Regular.woff2`.
  Licence: `licenses/jetbrains-mono-OFL.txt`.

Fallback notices (some wheels omit them):
- pyserial 3.5: https://github.com/pyserial/pyserial/blob/v3.5/LICENSE.txt
- proxy_tools 0.1.0: MIT, as declared in its package metadata (`licenses/proxy_tools-0.1.0-LICENSE.txt`)

The build (`tools/collect_licenses.py`) copies installed dependency notices, these
fallbacks and the WebView2 note into its `licenses` data folder, and fails if a
bundled package has no notice. The ZIP exposes them under `_internal/licenses`.
