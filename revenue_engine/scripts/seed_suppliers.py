"""
Add the built-in suppliers (engine/supplier_catalog.py) a database doesn't have yet.

    python scripts/seed_suppliers.py [--db-path PATH]

The API does the same when it starts, so this is only needed for a database
the app hasn't been started on. A supplier that already exists is left as it
is. Run from the revenue_engine/ directory.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from engine.db import init_db
from engine.supplier_presets import add_missing_suppliers


def main():
    parser = argparse.ArgumentParser(description="Add the built-in suppliers missing from the database")
    parser.add_argument("--db-path", default=None, help="SQLite DB path")
    args = parser.parse_args()

    conn = init_db(args.db_path)
    added = add_missing_suppliers(conn)
    for name in added:
        print(f"  Added '{name}'")
    print(f"{len(added)} supplier(s) added.")


if __name__ == "__main__":
    main()
