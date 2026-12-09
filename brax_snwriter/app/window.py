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

    window.events.closing += closing_guard(services.jobs, bus)
    window.events.closed += lambda: services.monitor and hasattr(services.monitor, 'stop') \
        and services.monitor.stop()
    # The window icon is taken from the file on Linux (Qt); on Windows it is the icon of the executable.
    webview.start(on_loaded, debug=args.debug, gui='qt' if sys.platform.startswith('linux') else None,
                  icon=str(APP_ICON) if APP_ICON.is_file() else None)
    return 0
