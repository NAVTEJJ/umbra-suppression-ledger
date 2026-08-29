"""Put Cortex Logistics back to zero.

Rehearsing can leave data on it, and the cold-start beat only lands if its stats
read 0 / 0 / 0 / Rs 0 with every bid marked 'fleet'. This wipes its rows without
touching the other tenants or the fleet prior they built.

    python reset_cortex.py
"""

import sqlite3
import sys

TABLES = ("signals", "entities", "decisions", "outcomes",
          "outcome_entities", "links", "placebo_links", "ledger")


def main():
    db = sqlite3.connect("umbra.db")
    row = db.execute(
        "SELECT tid FROM tenants WHERE name='Cortex Logistics'").fetchone()
    if not row:
        sys.exit("No Cortex Logistics tenant. Run seed_demo.py first.")
    t = row[0]
    for tbl in TABLES:
        db.execute("DELETE FROM {} WHERE tenant=?".format(tbl), (t,))
    db.commit()
    n, o = db.execute(
        "SELECT (SELECT COUNT(*) FROM signals WHERE tenant=?),"
        "       (SELECT COUNT(*) FROM outcomes WHERE tenant=?)", (t, t)).fetchone()
    print("Cortex reset: {} signals, {} outcomes".format(n, o))
    print("Its bids will now come entirely from the fleet prior.")


if __name__ == "__main__":
    main()
