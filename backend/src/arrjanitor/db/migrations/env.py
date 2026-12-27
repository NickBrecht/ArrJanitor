from __future__ import annotations

from alembic import context

from arrjanitor.db.models import Base

config = context.config
target_metadata = Base.metadata


def run_migrations_online() -> None:
    engine = config.attributes.get("engine")
    if engine is None:  # alembic CLI: pass -x db=/path/to.db
        from pathlib import Path

        from arrjanitor.db.session import make_engine

        engine = make_engine(Path(context.get_x_argument(as_dictionary=True)["db"]))
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()
        connection.commit()


run_migrations_online()
