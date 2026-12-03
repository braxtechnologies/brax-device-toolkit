"""Copy the notices of everything the Windows build bundles into its `licenses` folder.

Usage: python tools/collect_licenses.py DESTINATION

Each package's own notice files are copied from its installed metadata. A package whose wheel
ships none uses the fallback in the repository's `licenses` folder; without either the build
fails. The Tk interface is gone, so Tcl/Tk is no longer bundled or collected.
"""
import importlib.metadata as metadata
from pathlib import Path
import shutil
import sys

FALLBACKS = Path(__file__).resolve().parent.parent / 'licenses'
# The app (pyserial, pywebview and its Windows dependencies) plus the PyInstaller bootloader.
WINDOWS_PACKAGES = ('pyserial', 'pywebview', 'bottle', 'proxy_tools', 'typing_extensions',
                    'pythonnet', 'clr_loader', 'cffi', 'pycparser', 'pyinstaller')
# Some wheels omit their licence file; these copies are kept in the repository (see THIRD_PARTY_NOTICES.md).
FALLBACK_NOTICES = {('pyserial', '3.5'): 'pyserial-3.5-LICENSE.txt',
                    ('proxy_tools', '0.1.0'): 'proxy_tools-0.1.0-LICENSE.txt'}
WEBVIEW2_NOTICE = 'webview2-NOTICE.txt'


def installed(name):
    try:
        metadata.distribution(name)
        return True
    except metadata.PackageNotFoundError:
        return False


def _notices(distribution):
    return [p for p in distribution.files or []
            if any(word in p.name.lower() for word in ('license', 'licence', 'copying', 'notice'))
            and not str(p).endswith(('.py', '.pyc'))]


def collect(destination, names=WINDOWS_PACKAGES):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    for name in names:
        try:
            distribution = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            raise RuntimeError(f'{name} is not installed, so its license cannot be collected') from None
        notices = _notices(distribution)
        if not notices:
            fallback = FALLBACK_NOTICES.get((name, distribution.version))
            if not fallback:
                raise RuntimeError(f'Missing dependency license: {name} {distribution.version}')
            shutil.copyfile(FALLBACKS / fallback, destination / fallback)
            continue
        for item in notices:
            target = destination / name / str(item)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(distribution.locate_file(item), target)
    # pywebview ships Microsoft's WebView2 SDK DLLs (webview/lib); their terms are summarised here.
    shutil.copyfile(FALLBACKS / WEBVIEW2_NOTICE, destination / WEBVIEW2_NOTICE)
    base, version = Path(sys.base_prefix), f'python{sys.version_info.major}.{sys.version_info.minor}'
    # Windows keeps it beside python.exe; POSIX installs keep it in the standard library folder.
    found = [p for p in (base / 'LICENSE.txt', base / 'lib' / version / 'LICENSE.txt') if p.is_file()]
    if not found:
        raise RuntimeError('Python LICENSE.txt is missing')
    shutil.copyfile(found[0], destination / 'Python-LICENSE.txt')


if __name__ == '__main__':
    collect(Path(sys.argv[1]))
