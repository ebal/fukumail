"""FukuMail — a calm, self-hosted webmail."""
import os

from . import legacy

legacy.environment()   # before any module reads FUKUMAIL_*

_VERSION_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "VERSION")
try:
    with open(_VERSION_FILE, encoding="utf-8") as fh:
        __version__ = fh.read().strip()
except OSError:
    __version__ = "0.0.0-dev"
