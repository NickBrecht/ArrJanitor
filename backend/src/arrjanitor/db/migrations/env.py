from __future__ import annotations

from alembic import context

from arrjanitor.db.models import Base

config = context.config
target_metadata = Base.metadata


def run_migrations_online() -> None:
    engine = config.attributes.get("engine")
    if engine is None:  # alembic CLI: pass -x db=/path/to.db
        from pathlib import Path

        from arrjanitor.db.recovery import enable_transactional_ddl
        from arrjanitor.db.session import make_engine

        engine = enable_transactional_ddl(make_engine(Path(context.get_x_argument(as_dictionary=True)["db"])))
    with engine.connect() as connection:
        # Each migration and its version bump in one transaction. SQLite's DDL is transactional; it only rolls back
        # when the engine lets SQLAlchemy emit BEGIN (recovery.enable_transactional_ddl): engines without that
        # recipe behave as before (the driver runs DDL outside any transaction).
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            transactional_ddl=True,
            transaction_per_migration=True,
            on_version_apply=config.attributes.get("on_version_apply", ()),
        )
        with context.begin_transaction():
            context.run_migrations()
        connection.commit()


run_migrations_online()
