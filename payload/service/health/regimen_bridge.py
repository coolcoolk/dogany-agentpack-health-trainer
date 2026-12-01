"""Optional kit regimen SDK. No delivery, task writes, or alternate records."""
import os
from pathlib import Path
import sqlite3


def sdk():
    from pin_layout import _sdk
    service = Path(os.environ.get('KIT_LIFE_SERVICE_DIR') or Path(__file__).resolve().parent.parent)
    return _sdk(service / 'kit_life' / '__init__.py')


def session_end(conn, session_id):
    kit = sdk()
    if kit and callable(getattr(kit, 'regimen_session_end', None)):
        return kit.regimen_session_end(conn, session_id)
    return False

