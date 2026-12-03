"""App entry point (Windows packaging and Linux launcher). Device operations start only from the UI."""
import sys
from brax_snwriter.app import window

if __name__ == '__main__':
    sys.exit(window.main(sys.argv[1:]))
