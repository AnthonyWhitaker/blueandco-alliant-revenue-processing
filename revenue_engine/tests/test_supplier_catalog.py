"""The built-in supplier catalog, and adding its suppliers to a database (also done at API startup)."""

import logging

from fastapi.testclient import TestClient

from api.main import create_app
from engine import constants
from engine.supplier_catalog import CATALOG
from engine.supplier_presets import _PROFILE_FIELDS, add_missing_suppliers

CANONICAL_FIELDS = {v for k, v in vars(constants).items() if k.startswith("CANONICAL_") and isinstance(v, str)}

ACME = {
    "profile": dict(name="Acme Supply", contract_id="CAT-1", payor_filter_name="Acme", header_row=2),
    "column_map": [("Facility", "customer_name", True), ("Fee", "fee_amount")],
}


def names(conn) -> list[str]:
    return [r["name"] for r in conn.execute("SELECT name FROM supplier_profile ORDER BY id").fetchall()]


def column_map(conn, supplier: str) -> list[tuple]:
    return [tuple(r) for r in conn.execute(
        "SELECT m.source_column, m.canonical_field, m.is_required FROM supplier_column_map m "
        "JOIN supplier_profile s ON s.id = m.supplier_profile_id WHERE s.name = ? ORDER BY m.id", (supplier,)
    ).fetchall()]


# --- the catalog itself -----------------------------------------------------------

def test_catalog_entries_are_well_formed():
    seen = set()
    for entry in CATALOG:
        profile, name = entry["profile"], entry["profile"]["name"]
        assert name.strip() == name and name.casefold() not in seen, name
        seen.add(name.casefold())
        assert set(profile) <= set(_PROFILE_FIELDS), (name, set(profile) - set(_PROFILE_FIELDS))
        # Headers are compared without case or extra spaces, and SQL Server's unique index ignores case:
        # two entries that differ only that way would be one row there and two in SQLite.
        sources = [" ".join(m[0].lower().split()) for m in entry["column_map"]]
        assert len(sources) == len(set(sources)), name
        mapped = {m[1] for m in entry["column_map"]}
        assert mapped <= CANONICAL_FIELDS, (name, mapped - CANONICAL_FIELDS)
        # A file is only readable with a fee (or sales plus a fee rate) and a way to identify the facility.
        assert "fee_amount" in mapped or (profile.get("fee_rate") and "sales_amount" in mapped), name
        assert mapped & set(constants.REQUIRED_IDENTITY_FIELDS_ANY), name


# --- adding to a database -----------------------------------------------------------

def test_adds_every_catalog_supplier_to_an_empty_database(conn):
    added = add_missing_suppliers(conn)
    expected = [e["profile"]["name"] for e in CATALOG]
    assert added == expected and names(conn) == expected
    for entry in CATALOG:
        assert len(column_map(conn, entry["profile"]["name"])) == len(entry["column_map"])
    labcorp = conn.execute("SELECT fee_rate, header_row FROM supplier_profile WHERE name = 'Labcorp'").fetchone()
    assert (labcorp["fee_rate"], labcorp["header_row"]) == (0.03, 5)
    assert column_map(conn, "Viscot")[1] == ("Facility", "customer_name", 1)

    assert add_missing_suppliers(conn) == [] and names(conn) == expected


def test_an_existing_supplier_is_left_as_it_is(conn):
    conn.execute("INSERT INTO supplier_profile (name, contract_id, header_row) VALUES ('ACME supply', 'MINE', 7)")
    conn.commit()

    assert add_missing_suppliers(conn, [ACME]) == []      # same name, whatever the case
    row = conn.execute("SELECT name, contract_id, header_row FROM supplier_profile").fetchall()
    assert [tuple(r) for r in row] == [("ACME supply", "MINE", 7)]
    assert column_map(conn, "ACME supply") == []


def test_edits_and_renames_made_in_the_app_survive_a_restart(conn):
    assert add_missing_suppliers(conn, [ACME]) == ["Acme Supply"]
    assert column_map(conn, "Acme Supply") == [("Facility", "customer_name", 1), ("Fee", "fee_amount", 0)]
    conn.execute("UPDATE supplier_profile SET name = 'Acme Medical', contract_id = 'EDITED'")
    conn.execute("DELETE FROM supplier_column_map WHERE source_column = 'Fee'")
    conn.commit()

    assert add_missing_suppliers(conn, [ACME]) == []      # offered once: the rename doesn't bring it back
    assert names(conn) == ["Acme Medical"]
    assert conn.execute("SELECT contract_id FROM supplier_profile").fetchone()["contract_id"] == "EDITED"
    assert column_map(conn, "Acme Medical") == [("Facility", "customer_name", 1)]


def test_a_new_catalog_entry_is_added_next_to_the_existing_suppliers(conn):
    add_missing_suppliers(conn, [ACME])
    other = {"profile": dict(name="Brightwell Labs"), "column_map": [("Name", "customer_name"), ("Fee", "fee_amount")]}
    assert add_missing_suppliers(conn, [ACME, other]) == ["Brightwell Labs"]
    assert names(conn) == ["Acme Supply", "Brightwell Labs"]


def test_a_gpo_key_entry_is_added_in_member_match(conn, caplog):
    keyed = {**ACME, "profile": {**ACME["profile"], "identity_mode": "gpo_key"}}
    with caplog.at_level(logging.WARNING, logger="engine.supplier_presets"):
        assert add_missing_suppliers(conn, [keyed]) == ["Acme Supply"]
    assert conn.execute("SELECT identity_mode FROM supplier_profile").fetchone()["identity_mode"] == "member_match"
    assert any("added in member_match" in r.getMessage() for r in caplog.records)


# --- API startup ----------------------------------------------------------------------

def start_api(tmp_path, monkeypatch) -> list[str]:
    monkeypatch.setenv("REVENUE_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("REVENUE_OUTPUT_DIR", str(tmp_path / "outputs"))
    with TestClient(create_app()) as client:
        return [s["name"] for s in client.get("/api/suppliers").json()]


def test_startup_adds_the_catalog_suppliers(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("SEED_SUPPLIERS", "1")
    conn.execute("INSERT INTO supplier_profile (name, contract_id) VALUES ('Carolon', 'MINE')")
    conn.commit()

    listed = start_api(tmp_path, monkeypatch)
    assert sorted(listed) == sorted(e["profile"]["name"] for e in CATALOG)
    assert conn.execute("SELECT contract_id FROM supplier_profile WHERE name = 'Carolon'").fetchone()[0] == "MINE"
    assert start_api(tmp_path, monkeypatch) == listed      # a restart adds nothing


def test_startup_leaves_suppliers_alone_when_switched_off(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("SEED_SUPPLIERS", "0")
    assert start_api(tmp_path, monkeypatch) == []


def test_startup_survives_a_failing_catalog(conn, tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("SEED_SUPPLIERS", "1")
    monkeypatch.setattr("api.main.add_missing_suppliers", lambda conn: 1 / 0)
    with caplog.at_level(logging.ERROR, logger="api"):
        assert start_api(tmp_path, monkeypatch) == []
    assert any("could not add the built-in suppliers" in r.getMessage() for r in caplog.records)
