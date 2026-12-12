"""Streaming reader and SQLite normalizer for ARES VREO JSONL snapshots."""
import argparse
import gzip
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from . import db
from .normalize import ico_valid

SOURCE_ID = "ARES-VREO"
SOURCE_URL = "https://ares.gov.cz/otevrena-data/ares_vreo_all.tar.gz"
DEFAULT_RECORDS_PATH = Path(__file__).resolve().parents[1] / "data" / "ares" / "records.jsonl.gz"
COMMIT_EVERY = 5000


def _open_records(path: Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8")
    return path.open("r", encoding="utf-8")


def iter_records(path: str | Path = DEFAULT_RECORDS_PATH):
    """Yield JSON objects from plain or gzip-compressed JSON Lines, one at a time."""
    source = Path(path)
    with _open_records(source) as stream:
        for line_number, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"{source}:{line_number}: invalid JSONL record") from error
            if not isinstance(record, dict):
                raise ValueError(f"{source}:{line_number}: expected a JSON object")
            yield record


def _normalized(record: dict, line_number: int) -> tuple[str, dict]:
    name = record.get("obchodni_firma")
    ico = record.get("ico")
    if ico is not None and not isinstance(ico, str):
        ico = str(ico)
    if not isinstance(name, str) or not name.strip():
        if not ico:
            raise ValueError(f"ARES record {line_number}: missing obchodni_firma and ico")
        name = f"ARES entity {ico} (name unavailable)"
    digest = hashlib.sha256(json.dumps(record, sort_keys=True, ensure_ascii=False,
                                       separators=(",", ":")).encode("utf-8")).hexdigest()
    valid_ico = bool(ico and ico_valid(ico))
    entity_key = f"ARES:{ico}" if valid_ico else f"ARES:sha256:{digest}"
    address = record.get("sidlo") if isinstance(record.get("sidlo"), dict) else {}
    entity = {
        "name": name.strip(),
        "region": address.get("obec") or address.get("mop"),
        "nace": None,
        "role": "company",
        "legal_form": record.get("pravni_forma"),
        "synthetic": 0,
    }
    valid_from = record.get("datum_zapisu")
    valid_to = record.get("datum_vymazu")
    provenance = {
        "source_id": SOURCE_ID,
        "source_url": SOURCE_URL,
        "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "valid_from": valid_from,
        "valid_to": valid_to,
        "license_status": "OPEN_DATA",
        "verification_status": "UNVERIFIED",
        "raw_record_hash": digest,
    }
    location = {
        "entity_key": entity_key,
        "region": entity["region"],
        "address": address.get("text"),
    }
    identifier = None
    if ico:
        identifier = {
            "entity_key": entity_key,
            "id_type": "ico",
            "id_value": ico,
            "verification_status": "UNVERIFIED" if ico_valid(ico) else "REJECTED",
        }
    return entity_key, {"entity": entity, "location": location, "identifier": identifier,
                        "provenance": provenance}


def _put_if_changed(con, table: str, key: str, provenance: dict, **columns) -> bool:
    latest = con.execute(
        f"SELECT raw_record_hash FROM {table} WHERE key = ? ORDER BY version DESC LIMIT 1", (key,)
    ).fetchone()
    if latest and latest["raw_record_hash"] == provenance["raw_record_hash"]:
        return False
    db.put(con, table, key, provenance, **columns)
    return True


def ingest(con, path: str | Path = DEFAULT_RECORDS_PATH, limit: int | None = None) -> dict[str, int]:
    """Stream ARES JSONL into the append-only SQLite entities and identifier tables."""
    if limit is not None and limit < 0:
        raise ValueError("limit must be >= 0")

    source_provenance = {
        "source_id": SOURCE_ID,
        "source_url": SOURCE_URL,
        "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "license_status": "OPEN_DATA",
        "verification_status": "UNVERIFIED",
        "raw_record_hash": hashlib.sha256(SOURCE_URL.encode("utf-8")).hexdigest(),
    }
    _put_if_changed(con, "data_sources", SOURCE_ID, source_provenance,
                    name="ARES VREO", kind="PUBLIC_REGISTRY")

    stats = {"records": 0, "entities_written": 0, "identifiers_written": 0,
             "locations_written": 0, "unchanged": 0}
    for line_number, record in enumerate(iter_records(path), start=1):
        if limit is not None and stats["records"] >= limit:
            break
        entity_key, normalized = _normalized(record, line_number)
        provenance = normalized["provenance"]
        entity_changed = _put_if_changed(con, "entities", entity_key, provenance, **normalized["entity"])
        stats["entities_written"] += int(entity_changed)
        stats["locations_written"] += int(_put_if_changed(
            con, "entity_locations", f"{entity_key}:hq", provenance, **normalized["location"]))
        identifier = normalized["identifier"]
        if identifier:
            identifier_provenance = {
                **provenance,
                "verification_status": identifier["verification_status"],
            }
            stats["identifiers_written"] += int(_put_if_changed(
                con, "entity_identifiers", f"{entity_key}:ico", identifier_provenance, **identifier))
        if not entity_changed:
            stats["unchanged"] += 1
        stats["records"] += 1
        if stats["records"] % COMMIT_EVERY == 0:
            con.commit()
    con.commit()
    return stats


def _pg_insert(con, table: str, row: dict) -> bool:
    columns = list(row)
    values = [row[column] for column in columns]
    query = (f"INSERT INTO {table} ({', '.join(columns)}) "
             f"VALUES ({', '.join(['%s'] * len(columns))}) ON CONFLICT DO NOTHING RETURNING id")
    return con.execute(query, values).fetchone() is not None


def ingest_postgres(con, path: str | Path = DEFAULT_RECORDS_PATH,
                    limit: int | None = None) -> dict[str, int]:
    """Stream ARES data into the RHE PostgreSQL source/evidence/entity tables."""
    from psycopg.types.json import Jsonb

    from .ciod import uid

    if limit is not None and limit < 0:
        raise ValueError("limit must be >= 0")
    source_uuid = uid("ds", SOURCE_ID)
    con.execute("""INSERT INTO data_sources
        (id, source_name, source_type, base_url, access_method, license_status, update_frequency)
        VALUES (%s, %s, 'PUBLIC_REGISTRY', %s, 'scheduled-artifact', 'OPEN_DATA', 'daily')
        ON CONFLICT (id) DO NOTHING""", (source_uuid, SOURCE_ID, SOURCE_URL))
    stats = {"records": 0, "source_records_written": 0, "entities_written": 0,
             "evidence_records_written": 0, "identifiers_written": 0, "locations_written": 0}
    for line_number, record in enumerate(iter_records(path), start=1):
        if limit is not None and stats["records"] >= limit:
            break
        entity_key, normalized = _normalized(record, line_number)
        provenance = normalized["provenance"]
        digest = provenance["raw_record_hash"]
        entity_uuid = uid("ent", entity_key)
        external_id = str(record.get("ico") or digest)
        source_record_uuid = uid("sr", external_id, digest)
        raw_data = {
            "source": SOURCE_ID,
            "external_id": external_id,
            "record_type": "company_record",
            "raw_record": record,
            "raw_record_hash": digest,
        }
        source_written = _pg_insert(con, "source_records", {
            "id": source_record_uuid,
            "source_id": source_uuid,
            "external_id": external_id,
            "record_type": "company_record",
            "raw_data": Jsonb(raw_data),
            "content_hash": digest,
            "valid_from": provenance["valid_from"],
            "valid_to": provenance["valid_to"],
            "processing_status": "PROCESSED",
        })
        entity = normalized["entity"]
        changed = con.execute("""INSERT INTO entities
            (id, legal_name, country_code, entity_type, legal_form, entity_status)
            VALUES (%s, %s, 'CZ', %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
                legal_name = EXCLUDED.legal_name,
                legal_form = EXCLUDED.legal_form,
                entity_status = EXCLUDED.entity_status,
                updated_at = NOW()
            WHERE entities.legal_name IS DISTINCT FROM EXCLUDED.legal_name
               OR entities.legal_form IS DISTINCT FROM EXCLUDED.legal_form
               OR entities.entity_status IS DISTINCT FROM EXCLUDED.entity_status
            RETURNING id""", (entity_uuid, entity["name"], entity["role"], entity["legal_form"],
                               "INACTIVE" if record.get("datum_vymazu") else "ACTIVE")).fetchone()
        stats["entities_written"] += int(changed is not None)
        evidence_uuid = uid("ev", entity_key, digest)
        stats["evidence_records_written"] += int(_pg_insert(con, "evidence_records", {
            "id": evidence_uuid,
            "entity_id": entity_uuid,
            "source_record_id": source_record_uuid,
            "evidence_type": "company_record",
            "claim": "ARES VREO registry record",
            "verification_status": "UNVERIFIED",
        }))
        identifier = normalized["identifier"]
        if identifier:
            stats["identifiers_written"] += int(_pg_insert(con, "entity_identifiers", {
                "id": uid("idf", "ico", identifier["id_value"]),
                "entity_id": entity_uuid,
                "identifier_type": "ico",
                "identifier_value": identifier["id_value"],
                "country_code": "CZ",
                "verification_status": identifier["verification_status"],
                "evidence_id": evidence_uuid,
            }))
        address = record.get("sidlo") if isinstance(record.get("sidlo"), dict) else {}
        stats["locations_written"] += int(_pg_insert(con, "entity_locations", {
            "id": uid("loc", entity_key, digest),
            "entity_id": entity_uuid,
            "address": address.get("text"),
            "country_code": "CZ",
            "postal_code": address.get("psc"),
            "city": address.get("obec") or address.get("mop"),
            "region": address.get("okres") or address.get("mop"),
            "location_type": "registered_office",
            "evidence_id": evidence_uuid,
        }))
        stats["source_records_written"] += int(source_written)
        stats["records"] += 1
        if stats["records"] % COMMIT_EVERY == 0:
            con.commit()
    con.commit()
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_RECORDS_PATH,
                        help="ARES JSONL or JSONL.GZ (default: data/ares/records.jsonl.gz)")
    parser.add_argument("--db", default="clale.db", help="SQLite database path")
    parser.add_argument("--backend", choices=("sqlite", "postgres"), default="sqlite")
    parser.add_argument("--dsn", help="PostgreSQL connection string for --backend postgres")
    parser.add_argument("--limit", type=int, help="ingest at most this many records")
    args = parser.parse_args(argv)
    if args.backend == "sqlite":
        with db.connect(args.db) as con:
            stats = ingest(con, args.input, args.limit)
    else:
        from . import pg
        with pg.connect(args.dsn) as con:
            pg.migrate(con)
            stats = ingest_postgres(con, args.input, args.limit)
    print(json.dumps(stats, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
