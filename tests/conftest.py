import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core.event_bus import EventBus
from app.database.database import Database
from app.database.repositories import Repositories


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "test.db")
    yield database
    database.close()


@pytest.fixture
def repos(db):
    return Repositories(db)


@pytest.fixture
def bus():
    return EventBus()


@pytest.fixture
def wait_for():
    def wait(condition, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if condition():
                return True
            time.sleep(0.01)
        return False
    return wait
