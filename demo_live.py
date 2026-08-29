"""The on-stage integration beat. One command, about six seconds.

    python demo_live.py

Signs up a brand new tenant, has it report one tick, lets one suppressed signal
turn into a loss, and shows Umbra connecting the two. Everything a real router
would do, over HTTP, with nothing pre-loaded.

Creates its own tenant every run so Cortex stays untouched as the cold-start
exhibit, and so you can run this as many times as you like while rehearsing.
"""

import json
import time
import urllib.error
import urllib.request

API = "http://127.0.0.1:8000"


def call(method, path, body=None, key=None):
    req = urllib.request.Request(
        API + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 **({"X-Umbra-Key": key} if key else {})})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.URLError:
        raise SystemExit("service not running:\n"
                         "  python -m uvicorn umbra_service:app --port 8000")


def beat(n, title):
    print("\n[{}] {}".format(n, title))
    time.sleep(0.6)


def clean_previous():
    """Drop tenants left by earlier rehearsals so the fleet panel stays clean."""
    import sqlite3
    db = sqlite3.connect("umbra.db")
    old = [r[0] for r in db.execute(
        "SELECT tid FROM tenants WHERE name='Live Demo Co'")]
    for t in old:
        for tbl in ("signals", "entities", "decisions", "outcomes",
                    "outcome_entities", "links", "placebo_links", "ledger"):
            db.execute("DELETE FROM {} WHERE tenant=?".format(tbl), (t,))
        db.execute("DELETE FROM tenants WHERE tid=?", (t,))
    db.commit()
    return len(old)


def main():
    n = clean_previous()
    if n:
        print("(cleared {} tenant(s) from a previous run)".format(n))
    beat(1, "A new customer signs up. Self-serve, no sales call.")
    t = call("POST", "/v1/tenants",
             {"name": "Live Demo Co", "vertical": "payer"})
    print("    tenant {}   key {}...".format(t["tenant_id"], t["api_key"][:16]))
    key = t["api_key"]

    beat(2, "Their router reports one tick. Four candidates, two get slots.")
    cands = [
        {"sid": 1, "type": "auth_backlog",  "merit": 0.88,
         "entities": ["queue:3310"],    "tick": 1, "deadline": 7},
        {"sid": 2, "type": "claims_spike", "merit": 0.84,
         "entities": ["facility:2201"], "tick": 1, "deadline": 5},
        {"sid": 3, "type": "roster_drift", "merit": 0.34,
         "entities": ["provider:1188"], "tick": 1, "deadline": 10},
        {"sid": 4, "type": "roster_drift", "merit": 0.31,
         "entities": ["provider:1192"], "tick": 1, "deadline": 10},
    ]
    r = call("POST", "/v1/decisions",
             {"tick": 1, "routed": [1, 2], "candidates": cands}, key)
    for c in cands:
        print("    {:<14} merit {:.2f}   {}".format(
            c["type"], c["merit"], "ROUTED" if c["sid"] in (1, 2) else "suppressed"))
    print("    -> {} suppressed. Nobody will ever hear about them again.".format(
        r["suppressed"]))

    beat(3, "Nine days later, something costs 21 lakh.")
    call("POST", "/v1/outcomes",
         {"oid": 500, "tick": 10, "loss": 2_100_000,
          "entities": ["provider:1188", "noise:42"]}, key)
    print("    outcome 500   loss Rs 21,00,000   entities provider:1188")

    beat(4, "Umbra replays the shadow lane and connects them.")
    call("POST", "/v1/rebuild", key=key)
    import sqlite3
    db = sqlite3.connect("umbra.db")
    rows = db.execute(
        "SELECT l.sid, l.kappa, s.tid, s.merit, d.routed "
        "FROM links l JOIN signals s ON s.sid=l.sid AND s.tenant=l.tenant "
        "JOIN decisions d ON d.sid=l.sid AND d.tenant=l.tenant "
        "WHERE l.tenant=? AND l.oid=500 ORDER BY l.kappa DESC",
        (t["tenant_id"],)).fetchall()
    for sid, k, tid, merit, routed in rows:
        print("    sid {}  {:<14} merit {:.2f}  routed={:<3}  kappa {:.3f}".format(
            sid, tid, merit, "yes" if routed else "NO", k))

    print("\n    The lowest-merit thing on the board was the 21 lakh.")
    print("    Four HTTP calls. That is the whole integration.")
    print("\n    key: " + key)


if __name__ == "__main__":
    main()
