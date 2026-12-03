"""pywebview launcher for the Brax Device Toolkit UI."""
import argparse
from pathlib import Path

from brax_snwriter.app import paths

INDEX = Path(__file__).resolve().parent / 'web' / 'index.html'


def main(argv):
    parser = argparse.ArgumentParser(prog='brax-device-toolkit')
    parser.add_argument('--mock', action='store_true', help='Use simulated devices')
    parser.add_argument('--data-dir', type=Path, help='Override the data directory')
    parser.add_argument('--debug', action='store_true')
    args = parser.parse_args(argv)
    root = args.data_dir.resolve() if args.data_dir else paths.data_directory()
    root.mkdir(parents=True, exist_ok=True)
    import webview
    # Task 3 wires the Api (js_api) using root and args.mock.
    webview.create_window('Brax Device Toolkit', url=str(INDEX), js_api=None,
                          width=1280, height=800, min_size=(1024, 700))
    webview.start(debug=args.debug)
    return 0
