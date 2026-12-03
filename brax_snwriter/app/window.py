"""pywebview launcher for the Brax Device Toolkit UI."""
import argparse
import sys
import threading
from pathlib import Path

from brax_snwriter.app import mock, paths, services_factory
from brax_snwriter.app.api import Api
from brax_snwriter.app.bus import EventBus, activity_event

INDEX = Path(__file__).resolve().parent / 'web' / 'index.html'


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


def main(argv):
    parser = argparse.ArgumentParser(prog='brax-device-toolkit')
    parser.add_argument('--mock', action='store_true', help='Use simulated devices')
    parser.add_argument('--data-dir', type=Path, help='Override the data directory')
    parser.add_argument('--debug', action='store_true')
    args = parser.parse_args(argv)
    root = args.data_dir.resolve() if args.data_dir else paths.data_directory()
    root.mkdir(parents=True, exist_ok=True)
    import webview
    bus = EventBus()
    services = mock.build_services(bus, root) if args.mock else services_factory.build_real(bus, root)
    window = webview.create_window('Brax Device Toolkit', url=str(INDEX), js_api=Api(services, bus, root),
                                   width=1280, height=800, min_size=(1024, 700))
    # evaluate_js blocks until the page has loaded, so attach from the GUI-loop worker.
    def on_loaded():
        bus.attach(window)
        if services.monitor and hasattr(services.monitor, 'start'):
            services.monitor.start()

    window.events.closing += closing_guard(services.jobs, bus)
    window.events.closed += lambda: services.monitor and hasattr(services.monitor, 'stop') \
        and services.monitor.stop()
    webview.start(on_loaded, debug=args.debug, gui='qt' if sys.platform.startswith('linux') else None)
    return 0
