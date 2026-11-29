"""Banco SQLite (WAL) com SQLAlchemy 2.0. Um unico arquivo: simples de instalar, copiar e fazer backup."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    """UTC ingenuo (sem tzinfo): e assim que o SQLite guarda; conversoes de fuso ficam na borda."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    global _engine, _SessionLocal
    if _engine is None:
        settings = get_settings()
        _engine = create_engine(
            f"sqlite:///{settings.db_path.as_posix()}",
            connect_args={"check_same_thread": False, "timeout": 30},
            pool_pre_ping=True,
        )

        @event.listens_for(_engine, "connect")
        def _pragmas(dbapi_conn, _record):  # noqa: ANN001
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()

        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, autoflush=False)
    return _engine


def reset_engine() -> None:
    """Usado pelos testes para apontar para outro arquivo de banco."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


def init_db() -> None:
    from . import models  # noqa: F401  (registra as tabelas)

    engine = get_engine()
    Base.metadata.create_all(engine)
    _add_missing_columns(engine)
    _ensure_autoincrement(engine)
    _raise_id_floors(engine)


# tabelas cujo id aparece em pastas (data/clips/<id>, data/videos/<id>, data/exports/pub_<id>_...), no historico de
# tarefas e nos pacotes de publicacao: um id apagado nao pode voltar para outro registro
AUTOINCREMENT_TABLES = ("projects", "videos", "clips", "publications", "jobs")


def _ensure_autoincrement(engine) -> None:
    """Bancos de versoes anteriores criaram estas tabelas sem AUTOINCREMENT, e o SQLite reaproveitava o maior id
    apagado (um corte novo herdava a pasta, as tarefas e o pacote de exportacao do corte excluido).

    A tabela e refeita com o procedimento do SQLite para mudar a definicao (nova tabela, copia, troca de nome), com
    as chaves estrangeiras desligadas para a troca nao disparar as exclusoes em cascata. Roda uma vez por tabela."""
    from sqlalchemy.schema import CreateIndex, CreateTable

    with engine.connect() as conn:
        defs = dict(conn.exec_driver_sql("SELECT name, sql FROM sqlite_master WHERE type = 'table'").all())
    todo = [t for t in AUTOINCREMENT_TABLES if t in defs and "AUTOINCREMENT" not in (defs[t] or "").upper()]
    if not todo:
        return
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        cur.execute("PRAGMA foreign_keys=OFF")  # so vale fora de transacao
        cur.execute("BEGIN IMMEDIATE")
        try:
            for name in todo:
                sql = cur.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone()
                if sql is None or "AUTOINCREMENT" in (sql[0] or "").upper():
                    continue  # outro processo (backend ou worker) ja refez esta tabela
                table = Base.metadata.tables[name]
                tmp = f"{name}__autoinc"
                ddl = str(CreateTable(table).compile(dialect=engine.dialect)).strip()
                prefix = f"CREATE TABLE {name} ("
                if not ddl.startswith(prefix):
                    raise RuntimeError(f"definição inesperada da tabela {name}")
                cur.execute(f'DROP TABLE IF EXISTS "{tmp}"')
                cur.execute(f'CREATE TABLE "{tmp}" (' + ddl[len(prefix):])
                old_cols = [r[1] for r in cur.execute(f'PRAGMA table_info("{name}")').fetchall()]
                cols = ", ".join(f'"{c}"' for c in old_cols if c in table.columns)
                cur.execute(f'INSERT INTO "{tmp}" ({cols}) SELECT {cols} FROM "{name}"')
                cur.execute(f'DROP TABLE "{name}"')
                cur.execute(f'ALTER TABLE "{tmp}" RENAME TO "{name}"')
                for index in table.indexes:
                    cur.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
        finally:
            cur.execute("PRAGMA foreign_keys=ON")
    finally:
        raw.close()


def _folder_ids(folder, pattern: str) -> int:
    import re

    best = 0
    try:
        for p in folder.iterdir():
            m = re.match(pattern, p.name)
            if m:
                best = max(best, int(m.group(1)))
    except OSError:
        return best
    return best


def _raise_id_floors(engine) -> None:
    """O proximo id passa tambem das pastas que ficaram no disco (de registros apagados antes do AUTOINCREMENT):
    um corte novo nunca reaproveita a pasta ou o pacote de exportacao de outro."""
    from sqlalchemy import text

    s = get_settings()
    floors = {"videos": _folder_ids(s.videos_dir, r"^(\d+)$"), "clips": _folder_ids(s.clips_dir, r"^(\d+)$"),
              "publications": _folder_ids(s.data_dir / "exports", r"^pub_(\d+)_"),
              "projects": _folder_ids(s.assets_dir / "brand", r"^(\d+)$")}
    with engine.begin() as conn:
        for name, floor in floors.items():
            if floor <= 0:
                continue
            seq = conn.execute(text("SELECT seq FROM sqlite_sequence WHERE name = :n"), {"n": name}).first()
            if seq is None:
                conn.execute(text("INSERT INTO sqlite_sequence (name, seq) VALUES (:n, :s)"), {"n": name, "s": floor})
            elif int(seq[0] or 0) < floor:
                conn.execute(text("UPDATE sqlite_sequence SET seq = :s WHERE name = :n"), {"n": name, "s": floor})


def _add_missing_columns(engine) -> None:
    """create_all nao altera tabelas que ja existem: uma coluna nova e anulavel e acrescentada aqui (bancos de
    versoes anteriores). Colunas obrigatorias novas precisariam de uma migracao de verdade."""
    from sqlalchemy import inspect, text

    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have or not col.nullable or col.primary_key:
                    continue
                kind = col.type.compile(dialect=engine.dialect)
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {kind}'))


def new_session() -> Session:
    get_engine()
    assert _SessionLocal is not None
    return _SessionLocal()


@contextmanager
def session_scope() -> Iterator[Session]:
    db = new_session()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_db() -> Iterator[Session]:
    """Dependencia do FastAPI."""
    db = new_session()
    try:
        yield db
    finally:
        db.close()
