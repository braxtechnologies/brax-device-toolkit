"""pywebview launcher for the Brax Device Toolkit UI."""
import argparse
import os
import sys
import threading
from pathlib import Path

from brax_snwriter.app import mock, paths, services_factory
from brax_snwriter.app.api import Api
from brax_snwriter.app.bus import EventBus, activity_event

INDEX = Path(__file__).resolve().parent / 'web' / 'index.html'
APP_ICON = Path(__file__).resolve().parents[1] / 'assets' / 'app-icon.png'
APP_ICON_WINDOWS = APP_ICON.with_suffix('.ico')
APP_ID = 'BraxTechnologies.DeviceToolkit'


def closing_guard(jobs, bus):
    """A window 'closing' handler: keeps the window open while a device operation runs.

    pywebview cancels the close when a closing handler returns False. Closing the app mid-job
    would cut the USB link in the middle of a phone operation.
    """
    def on_closing():
        job = jobs.current() if jobs else None
        if job and job['state'] == 'running':
            event = activity_event(f'The window stays open while {job["kind"]} is running. Wait until it '
                                   'finishes, or cancel it, then close the window.', 'warn')
            # The handler runs on the GUI thread; evaluate_js from there would wait on itself.
            threading.Thread(target=bus.emit, args=(event,), daemon=True).start()
            return False
        return True
    return on_closing


def use_system_certificates():
    """On Windows, verify HTTPS through the Windows certificate store instead of OpenSSL's own.

    Python's OpenSSL only sees root certificates already in the store and cannot fetch a missing
    intermediate, so a chain such as Let's Encrypt YE1 -> Root YE -> ISRG Root X2 fails with
    CERTIFICATE_VERIFY_FAILED although Windows (and every browser) trusts it. Verification stays on.
    """
    if sys.platform != 'win32':
        return False
    try:
        import truststore
    except ImportError:
        return False
    truststore.inject_into_ssl()
    return True


def claim_taskbar_identity():
    """On Windows, give the process its own taskbar identity.

    Started from source the process is python.exe, so without this the taskbar groups the window with
    Python and shows Python's icon whatever icon the window has.
    """
    if sys.platform != 'win32':
        return False
    import ctypes
    try:
        return ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID) == 0
    except (AttributeError, OSError):
        return False


def window_icon_setter(window, icon=APP_ICON_WINDOWS):
    """A window 'shown' handler for Windows: puts the app icon on the title bar and the taskbar.

    pywebview takes the window icon from the running executable there: right for the packaged app,
    but Python's own icon when the app is started from source.
    """
    def on_shown():
        if sys.platform != 'win32' or not Path(icon).is_file():
            return False
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadImageW.argtypes = (wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int,
                                      ctypes.c_int, wintypes.UINT)
        user32.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        try:
            hwnd = window.native.Handle.ToInt64()
        except Exception:   # no native window (another GUI backend): the icon stays as it is
            return False
        done = False
        # IMAGE_ICON = 1, LR_LOADFROMFILE = 0x10, WM_SETICON = 0x80; ICON_SMALL = 0 (title bar), ICON_BIG = 1 (taskbar)
        for which, metric in ((0, 49), (1, 11)):   # SM_CXSMICON, SM_CXICON
            size = user32.GetSystemMetrics(metric)
            handle = user32.LoadImageW(None, str(icon), 1, size, size, 0x10)
            if handle:
                user32.SendMessageW(hwnd, 0x80, which, handle)   # the icon lives as long as the window
                done = True
        return done
    return on_shown


def main(argv):
    use_system_certificates()
    parser = argparse.ArgumentParser(prog='brax-device-toolkit')
    parser.add_argument('--mock', action='store_true', help='Use simulated devices')
    parser.add_argument('--data-dir', type=Path, help='Override the data directory')
    parser.add_argument('--debug', action='store_true')
    args = parser.parse_args(argv)
    root = args.data_dir.resolve() if args.data_dir else paths.data_directory()
    root.mkdir(parents=True, exist_ok=True)
    if sys.platform.startswith('linux'):
        os.environ.setdefault('QT_API', 'pyside6')   # QtPy: the LGPL binding this app installs and bundles
    import webview
    claim_taskbar_identity()
    bus = EventBus()
    services = mock.build_services(bus, root) if args.mock else services_factory.build_real(bus, root)
    # After an update: the new package is already started; close this window from another thread.
    def close_window():
        threading.Timer(0.5, lambda: webview.windows and webview.windows[0].destroy()).start()

    window = webview.create_window('Brax Device Toolkit', url=str(INDEX),
                                   js_api=Api(services, bus, root, restart=close_window),
                                   width=1280, height=800, min_size=(1024, 700))
    # evaluate_js blocks until the page has loaded, so attach from the GUI-loop worker.
    def on_loaded():
        bus.attach(window)
        if services.monitor and hasattr(services.monitor, 'start'):
            services.monitor.start()
        if services.update and hasattr(services.update, 'start'):
            services.update.start()     # looks for a newer toolkit in the background

    window.events.shown += window_icon_setter(window)
    window.events.closing += closing_guard(services.jobs, bus)
    window.events.closed += lambda: services.monitor and hasattr(services.monitor, 'stop') \
        and services.monitor.stop()
    # The window icon is taken from the file on Linux (Qt); on Windows window_icon_setter puts it on.
    webview.start(on_loaded, debug=args.debug, gui='qt' if sys.platform.startswith('linux') else None,
                  icon=str(APP_ICON) if APP_ICON.is_file() else None)
    return 0
