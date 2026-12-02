"""Alembic environment. The server hands in its connection; the CLI uses `sqlalchemy.url`,
or `-x url=sqlite:///…` to point it elsewhere."""

from __future__ import annotations

from alembic import context
from sqlalchemy import Connection, create_engine

from slskd_mcp.state._models import Base


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        render_as_batch=True,  # SQLite alters a table by copying it
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


connection = context.config.attributes.get("connection")
if isinstance(connection, Connection):
    _run(connection)
else:
    url = context.get_x_argument(as_dictionary=True).get("url") or context.config.get_main_option(
        "sqlalchemy.url"
    )
    assert url, "set sqlalchemy.url in alembic.ini, or pass -x url=sqlite:///…"
    with create_engine(url).connect() as conn:
        _run(conn)
