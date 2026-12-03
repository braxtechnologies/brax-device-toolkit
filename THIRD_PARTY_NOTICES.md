# Third-party components

Brax source code is covered by LICENSE. Dependencies retain their own licenses.
Packaged builds include Python (PSF license), Tcl/Tk (their BSD-style licenses),
pyserial (BSD license) and the PyInstaller bootloader (GPL with its distribution
exception). Preserve the notices supplied with these components. Their inclusion
does not change the license on Brax's code.

SP Flash Tool, MediaTek download agents, Android platform-tools, USB drivers and
OS images are external, separately licensed software. They are not in this source
repository or its current release bundle. Obtain these components from their approved distributors and retain their
license notices. The MIT license for this project does not grant permission to
redistribute them.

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

Fallback notices (some Windows wheels omit them):
- pyserial 3.5: https://github.com/pyserial/pyserial/blob/v3.5/LICENSE.txt
- Tcl: https://github.com/tcltk/tcl/blob/core-8-6-14/license.terms

The build copies installed dependency notices and these fallbacks into its
`licenses` data folder. The ZIP exposes them under `_internal/licenses`.
