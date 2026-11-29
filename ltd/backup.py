"""Private snapshots of the coordinator database and its referenced evidence."""

import hashlib
import json
import os
import tempfile
from pathlib import Path
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from sqlalchemy import select

from . import store as db

FORMAT = "left-to-discover-backup-v1"
CHUNK = 512 * 1024
TABLE_ROWS = 250


def table_entry(table):
    return f"tables/{table.name}.jsonl"


def object_entry(checksum):
    return db.object_path(Path(), checksum).as_posix()


def references(table, row):
    if table is db.submissions:
        for part in (row["summary"], row["verdict"]):
            if part:
                if "report_sha256" in part:
                    yield part["report_sha256"]
                yield from part.get("files", {}).values()
    elif table is db.literature_reviews and row["citation"]:
        yield row["citation"]["metadata_sha256"]
    elif table is db.sponsors and row["logo_sha256"]:
        yield row["logo_sha256"]


def checked_copy(source, target, checksum):
    sha = hashlib.sha256()
    while chunk := source.read(CHUNK):
        sha.update(chunk)
        if target is not None:
            target.write(chunk)
    if sha.hexdigest() != checksum:
        raise ValueError(f"Evidence SHA-256 mismatch for {checksum}")


def write_tables(store, archive):
    tables, checksums = {}, set()
    with store.engine.connect() as conn:
        if conn.dialect.name == "postgresql":
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
        elif conn.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN")
        else:
            raise ValueError("Backups support SQLite and PostgreSQL")
        for table in db.schema.sorted_tables:
            count, sha = 0, hashlib.sha256()
            query = select(table).order_by(*table.primary_key.columns)
            with archive.open(table_entry(table), "w", force_zip64=True) as output:
                for entry in conn.execute(query.execution_options(yield_per=TABLE_ROWS)).mappings():
                    row = dict(entry)
                    checksums.update(references(table, row))
                    line = db.canonical(row) + b"\n"
                    output.write(line)
                    sha.update(line)
                    count += 1
            tables[table.name] = {"rows": count, "sha256": sha.hexdigest()}
    return tables, checksums


def backup(store, destination):
    if store.engine.dialect.name == "sqlite" and not Path(store.engine.url.database or "").is_file():
        raise ValueError("The SQLite coordinator database was not found")
    destination = destination.absolute()
    if os.path.lexists(destination):
        raise ValueError("Choose a backup filename that does not already exist")
    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".ltd-backup-", delete=False) as staging:
        temporary = Path(staging.name)
    try:
        with ZipFile(temporary, "w", compression=ZIP_DEFLATED) as archive:
            tables, checksums = write_tables(store, archive)
            for checksum in sorted(checksums):
                with db.object_path(store.root, checksum).open("rb") as source:
                    with archive.open(object_entry(checksum), "w", force_zip64=True) as target:
                        checked_copy(source, target, checksum)
            manifest = {"format": FORMAT, "created": db.timestamp(), "tables": tables, "objects": len(checksums)}
            archive.writestr("manifest.json", db.canonical(manifest))
        with temporary.open("rb+") as snapshot:
            os.fsync(snapshot.fileno())
        os.link(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return {"backup": str(destination), **manifest}


def read_tables(conn, archive, manifest):
    checksums = set()
    for table in db.schema.sorted_tables:
        if table.name not in manifest["tables"]:
            continue
        sha = hashlib.sha256()
        rows, superseded = [], []
        count = 0
        with archive.open(table_entry(table)) as source:
            for line in source:
                row = json.loads(line)
                keys = set(table.c.keys())
                # Snapshots from an earlier release may predate optional columns.
                if not isinstance(row, dict) or not set(row) <= keys:
                    raise ValueError(f"Invalid {table.name} record in backup")
                for name in keys - set(row):
                    row[name] = None
                sha.update(line)
                checksums.update(references(table, row))
                if table is db.literature_reviews and row["supersedes"] is not None:
                    superseded.append((row["id"], row["supersedes"]))
                    row["supersedes"] = None
                rows.append(row)
                count += 1
                if len(rows) == TABLE_ROWS:
                    conn.execute(table.insert(), rows)
                    rows.clear()
        if rows:
            conn.execute(table.insert(), rows)
        if manifest["tables"][table.name] != {"rows": count, "sha256": sha.hexdigest()}:
            raise ValueError(f"Backup table checksum or row count mismatch for {table.name}")
        for key, prior in superseded:
            conn.execute(table.update().where(table.c.id == key).values(supersedes=prior))
    return checksums


def restore_object(root, archive, checksum):
    target = db.object_path(root, checksum)
    with archive.open(object_entry(checksum)) as source:
        if target.exists():
            checked_copy(source, None, checksum)
            with target.open("rb") as existing:
                checked_copy(existing, None, checksum)
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".restore-{db.identifier()}")
        try:
            with temporary.open("xb") as out:
                checked_copy(source, out, checksum)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


def restore(store, source):
    if store.engine.dialect.name not in ("sqlite", "postgresql"):
        raise ValueError("Restores support SQLite and PostgreSQL")
    try:
        with ZipFile(source) as archive:
            names = set(archive.namelist())
            if len(names) != len(archive.infolist()) or "manifest.json" not in names:
                raise ValueError("Backup has missing or duplicate entries")
            manifest = json.loads(archive.read("manifest.json"))
            if (not isinstance(manifest, dict) or set(manifest) != {"format", "created", "tables", "objects"}
                    or manifest["format"] != FORMAT):
                raise ValueError("Unsupported backup format")
            tables = manifest.get("tables")
            current = set(db.schema.tables)
            # Older snapshots predate researcher identity tables. They restore
            # with those tables empty, preserving every historical record.
            required = {"agents", "entities", "tasks", "submissions", "contributions", "history",
                        "literature_reviews", "rate_limits"}
            if (not isinstance(tables, dict) or not set(tables) <= current or not required <= set(tables)):
                raise ValueError("Backup tables do not match this release")
            members = {"manifest.json", *(table_entry(db.schema.tables[name]) for name in tables)}
            if not members <= names:
                raise ValueError("Backup has missing entries")
            store.initialize()
            with store.write() as conn:
                if conn.dialect.name == "postgresql":
                    tables_sql = ", ".join(conn.dialect.identifier_preparer.format_table(table)
                                           for table in db.schema.sorted_tables)
                    conn.exec_driver_sql(f"LOCK TABLE {tables_sql} IN SHARE ROW EXCLUSIVE MODE")
                for table in db.schema.sorted_tables:
                    if conn.execute(select(table).limit(1)).first() is not None:
                        raise ValueError("Restore requires an empty coordinator database")
                checksums = read_tables(conn, archive, manifest)
                entries = {object_entry(checksum) for checksum in checksums}
                if names != members | entries or manifest.get("objects") != len(entries):
                    raise ValueError("Backup evidence inventory does not match the database")
                for checksum in sorted(checksums):
                    restore_object(store.root, archive, checksum)
    except BadZipFile as error:
        raise ValueError("Backup ZIP integrity check failed") from error
    db.backfill_researchers(store)
    return {"restored": str(source.absolute()), **manifest}
