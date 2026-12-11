from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker


def build_engine(database_url: str) -> Engine:
    # hide_parameters keeps bound values (which include tokens) out of errors and logs.
    return create_engine(
        database_url, pool_pre_ping=True, pool_size=10, max_overflow=20, hide_parameters=True
    )


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


def advisory_xact_lock(session: Session, key: str) -> None:
    """Serialise work on `key` across processes until the session's transaction ends."""
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
