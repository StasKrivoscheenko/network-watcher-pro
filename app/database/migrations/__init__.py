"""Ordered schema migrations tracked with ``PRAGMA user_version``.

Add a module exposing ``STATEMENTS`` and append it to ``MIGRATIONS``; never edit a released one.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from sqlalchemy import Engine

from app.database.migrations import m0001_initial

log = logging.getLogger(__name__)
MIGRATIONS: list[Sequence[str]] = [m0001_initial.STATEMENTS]


class SchemaTooNewError(RuntimeError):
    """The database was written by a newer application version."""


def migrate(engine: Engine, migrations: Sequence[Sequence[str]] | None = None) -> int:
    steps = MIGRATIONS if migrations is None else migrations
    raw = engine.raw_connection()
    try:
        connection = raw.driver_connection
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > len(steps):
            raise SchemaTooNewError(f"Database schema {version} is newer than this version supports ({len(steps)}).")
        for number, statements in enumerate(steps[version:], start=version + 1):
            log.info("Applying database migration %d", number)
            try:
                connection.execute("BEGIN IMMEDIATE")
                for statement in statements:
                    connection.execute(statement)
                connection.execute(f"PRAGMA user_version = {number}")
                connection.execute("COMMIT")
            except Exception:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        return len(steps)
    finally:
        raw.close()
