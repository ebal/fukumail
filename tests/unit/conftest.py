"""Shared helpers. Tests run inside the FukuMail image (see scripts/test.sh), where
the app lives in /app; locally, set PYTHONPATH=app."""
import importlib.util
import os
import pathlib
import sys

ROOT = pathlib.Path(os.environ.get("FUKUMAIL_APP", pathlib.Path(__file__).resolve().parents[2] / "app"))
sys.path.insert(0, str(ROOT))


def load_plugin(plugin_id):
    """Import app/plugins/<id>/plugin.py as a module (plugin folders have dashes)."""
    path = ROOT / "plugins" / plugin_id / "plugin.py"
    spec = importlib.util.spec_from_file_location(f"plugin_{plugin_id.replace('-', '_')}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
