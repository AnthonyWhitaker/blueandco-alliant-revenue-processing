"""
Seed script: loads the reference data a Guerbet run needs and links the two
recurring known aliases from guerbet_processor.py. Guerbet itself comes from
engine/supplier_catalog.py and is added here only if the database doesn't
have it yet (the API also adds it at startup).

Run from the revenue_engine/ directory:
    python scripts/seed_guerbet.py

Optional flags:
    --db-path PATH         SQLite DB path (default: data/revenue.db)
    --account-list PATH    Load Account List.xlsx immediately
    --ledger PATH          Load Ledger.xlsx immediately
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from engine.db import init_db, execute_insert_ignore, execute_select
from engine.normalizer import normalize_key
from engine.supplier_catalog import GUERBET
from engine.supplier_presets import apply_preset

# ---------------------------------------------------------------------------
# Known aliases — hardcoded in guerbet_processor.py, now in DB
# ---------------------------------------------------------------------------
GUERBET_KNOWN_ALIASES = [
    # (raw_name, entity_code_hint, jde_number)
    # These must be linked to member IDs after Account List is loaded.
    # Stored here as raw names + JDE numbers so they can be resolved later.
    {
        "raw_name": "OH MUHLENBERG LLC",
        "jde_number": "854488",
        "target_entity_code": "KY0039",
        "notes": "Maps to Owensboro Health (KY0039)",
    },
    {
        "raw_name": "RESURGEONS ORTHOLINK",
        "jde_number": None,
        "target_entity_code": "656982",
        "notes": "Maps to United Musculoskeletal Partners - UMP (656982)",
    },
]


def seed_guerbet(
    conn,
    account_list_path: str = None,
    ledger_path: str = None,
) -> None:
    print("Seeding Guerbet...")

    row = conn.execute("SELECT id FROM supplier_profile WHERE name = ?", (GUERBET["profile"]["name"],)).fetchone()
    sp_id = row["id"] if row else apply_preset(conn, GUERBET)
    print(f"  Supplier profile ID: {sp_id} ({'already there, left as it is' if row else 'added'})")

    # Load Account List if provided
    if account_list_path:
        from engine.member_loader import load_account_list
        print(f"  Loading Account List from: {account_list_path}")
        inserted, skipped, _ = load_account_list(conn, account_list_path)
        print(f"  Members: {inserted:,} loaded, {skipped} skipped")

    # Load Ledger if provided
    if ledger_path:
        from engine.payment_resolver import load_ledger_from_excel
        print(f"  Loading Ledger from: {ledger_path}")
        count = load_ledger_from_excel(conn, ledger_path)
        print(f"  Ledger: {count} entries loaded")

    # Seed known aliases (attempt to link by entity code / JDE if members are loaded)
    n_members = conn.execute("SELECT COUNT(*) FROM member").fetchone()[0]
    if n_members > 0:
        print("  Seeding known Guerbet aliases...")
        for alias_def in GUERBET_KNOWN_ALIASES:
            raw_name = alias_def["raw_name"]
            jde_num = alias_def.get("jde_number")
            target_entity_code = alias_def.get("target_entity_code")
            canon = normalize_key(raw_name)
            member_row = None
            if target_entity_code:
                member_row = execute_select(
                    conn,
                    "SELECT id FROM member WHERE entity_code = ? AND is_active = 1 LIMIT 1",
                    (target_entity_code,),
                ).fetchone()
            if not member_row:
                print(f"    Warning: no active member found for entity code "
                      f"'{target_entity_code}' — alias '{raw_name}' not linked")
                continue
            try:
                execute_insert_ignore(
                    conn,
                    """
                    INSERT OR IGNORE INTO member_alias
                        (member_id, supplier_profile_id, raw_name, canonical_key,
                         jde_number, approved_by, approved_at)
                    VALUES (?, ?, ?, ?, ?, 'seed_script', CURRENT_TIMESTAMP)
                    """,
                    (member_row["id"], sp_id, raw_name, canon, jde_num),
                )
            except Exception:
                pass
        conn.commit()
        print(f"  Known aliases seeded (link members in Admin > Aliases if needed)")
    else:
        print("  No members loaded yet -- run Admin > Members to load Account List first,")
        print("  then the known aliases will auto-link on first Review.")

    print("\nGuerbet seeding complete.")
    print(f"Supplier profile ID: {sp_id}")
    print("Next steps:")
    print("  1. Load Account List.xlsx via Admin > Members (or pass --account-list)")
    print("  2. Load Ledger.xlsx via Admin > Payment Ledger (or pass --ledger)")
    print("  3. Upload a Guerbet raw file via the Upload page")


def main():
    parser = argparse.ArgumentParser(description="Seed Guerbet supplier profile")
    parser.add_argument("--db-path", default=None, help="SQLite DB path")
    parser.add_argument("--account-list", default=None, help="Path to Account List.xlsx")
    parser.add_argument("--ledger", default=None, help="Path to Ledger.xlsx")
    args = parser.parse_args()

    conn = init_db(args.db_path)
    seed_guerbet(conn, account_list_path=args.account_list, ledger_path=args.ledger)


if __name__ == "__main__":
    main()
