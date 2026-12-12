import gzip
import json
import sqlite3

import pytest

from clale_core import ares, db


RECORD = {
    "rejstrik": "OR",
    "ico": "00006947",
    "obchodni_firma": "Testovací společnost s.r.o.",
    "pravni_forma": "112",
    "sidlo": {"obec": "Praha", "text": "Testovací 1, Praha"},
    "datum_zapisu": "2000-01-01",
}


def _write_jsonl_gz(path, records):
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")


def test_stream_reads_default_gzip_jsonl_format(tmp_path):
    path = tmp_path / "records.jsonl.gz"
    _write_jsonl_gz(path, [RECORD, {**RECORD, "ico": "00006948"}])
    assert list(ares.iter_records(path)) == [RECORD, {**RECORD, "ico": "00006948"}]


def test_ingest_normalizes_entities_and_is_idempotent(tmp_path):
    path = tmp_path / "records.jsonl.gz"
    _write_jsonl_gz(path, [RECORD])
    con = db.connect(str(tmp_path / "ares.db"))

    first = ares.ingest(con, path)
    second = ares.ingest(con, path)

    assert first["entities_written"] == first["identifiers_written"] == first["locations_written"] == 1
    assert second["records"] == second["unchanged"] == 1
    assert second["entities_written"] == second["identifiers_written"] == second["locations_written"] == 0
    entity = db.current(con, "entities")[0]
    assert (entity["key"], entity["name"], entity["region"], entity["role"], entity["synthetic"]) == (
        "ARES:00006947", RECORD["obchodni_firma"], "Praha", "company", 0)
    identifier = db.current(con, "entity_identifiers")[0]
    assert (identifier["id_type"], identifier["id_value"], identifier["verification_status"]) == (
        "ico", "00006947", "UNVERIFIED")
    assert con.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 1


def test_ingest_rejects_bad_ico_without_losing_record(tmp_path):
    path = tmp_path / "records.jsonl"
    path.write_text(json.dumps({**RECORD, "ico": "00006948"}) + "\n", encoding="utf-8")
    con = db.connect(str(tmp_path / "ares.db"))

    ares.ingest(con, path)

    assert db.current(con, "entities")[0]["synthetic"] == 0
    assert db.current(con, "entity_identifiers")[0]["verification_status"] == "REJECTED"
    assert db.current(con, "entities")[0]["key"].startswith("ARES:sha256:")


def test_invalid_ico_does_not_merge_different_records(tmp_path):
    path = tmp_path / "records.jsonl"
    records = [
        {**RECORD, "ico": "00006948"},
        {**RECORD, "ico": "00006948", "obchodni_firma": "Jiný subjekt s.r.o."},
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
    con = db.connect(str(tmp_path / "ares.db"))

    ares.ingest(con, path)

    assert con.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 2
    assert {row["verification_status"] for row in db.current(con, "entity_identifiers")} == {"REJECTED"}


def test_postgres_ingest_writes_source_entity_and_evidence(pg_db, tmp_path):
    path = tmp_path / "records.jsonl.gz"
    _write_jsonl_gz(path, [RECORD])

    first = ares.ingest_postgres(pg_db, path)
    second = ares.ingest_postgres(pg_db, path)

    assert first == {
        "records": 1, "source_records_written": 1, "entities_written": 1, "evidence_records_written": 1,
        "identifiers_written": 1, "locations_written": 1,
    }
    assert second == {
        "records": 1, "source_records_written": 0, "entities_written": 0, "evidence_records_written": 0,
        "identifiers_written": 0, "locations_written": 0,
    }
    raw = pg_db.execute("SELECT raw_data FROM source_records WHERE external_id = %s",
                        (RECORD["ico"],)).fetchone()["raw_data"]
    assert raw["raw_record"] == RECORD
    entity = pg_db.execute("SELECT legal_name, legal_form FROM entities").fetchone()
    assert (entity["legal_name"], entity["legal_form"]) == (
        RECORD["obchodni_firma"], RECORD["pravni_forma"])
    assert pg_db.execute(
        "SELECT COUNT(*) AS n FROM evidence_records WHERE evidence_type = 'company_record'"
    ).fetchone()["n"] == 1


def test_malformed_jsonl_reports_source_line(tmp_path):
    path = tmp_path / "records.jsonl"
    path.write_text("{}\nnot-json\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"records.jsonl:2"):
        list(ares.iter_records(path))


def test_ingest_preserves_missing_name_as_explicit_unverified_placeholder(tmp_path):
    path = tmp_path / "records.jsonl.gz"
    _write_jsonl_gz(path, [{**RECORD, "obchodni_firma": None}])
    con = db.connect(str(tmp_path / "ares.db"))

    ares.ingest(con, path)

    assert db.current(con, "entities")[0]["name"] == "ARES entity 00006947 (name unavailable)"


def test_ingest_rejects_missing_name_and_identifier(tmp_path):
    path = tmp_path / "records.jsonl.gz"
    _write_jsonl_gz(path, [{**RECORD, "obchodni_firma": None, "ico": None}])
    con = db.connect(str(tmp_path / "ares.db"))
    with pytest.raises(ValueError, match="missing obchodni_firma and ico"):
        ares.ingest(con, path)
    assert con.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 0


def test_history_is_append_only_when_record_changes(tmp_path):
    path = tmp_path / "records.jsonl"
    path.write_text(json.dumps(RECORD) + "\n", encoding="utf-8")
    con = db.connect(str(tmp_path / "ares.db"))
    ares.ingest(con, path)
    path.write_text(json.dumps({**RECORD, "obchodni_firma": "Nový název s.r.o."}) + "\n", encoding="utf-8")

    ares.ingest(con, path)

    history = db.history(con, "entities", "ARES:00006947")
    assert [row["version"] for row in history] == [1, 2]
    assert [row["name"] for row in history] == [RECORD["obchodni_firma"], "Nový název s.r.o."]
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("DELETE FROM entities")
