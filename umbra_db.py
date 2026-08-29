"""Multi-tenant storage.

One sqlite file, tenant_id on every row. TenantLane exposes the same surface as
the single-tenant ShadowLane so attribution and the estimator run unchanged
against either.

Tenant isolation is enforced in the query layer, not by convention: every read
and write goes through a TenantLane bound to one tenant id, and there is no
method on it that can reach another tenant's rows.
"""

import os
import secrets
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants (
  tid       TEXT PRIMARY KEY,
  name      TEXT NOT NULL,
  api_key   TEXT NOT NULL UNIQUE,
  vertical  TEXT,
  created   REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS signals (
  tenant TEXT NOT NULL, sid INTEGER NOT NULL, tick INTEGER, tid TEXT,
  merit REAL, deadline INTEGER,
  PRIMARY KEY (tenant, sid)
);
CREATE TABLE IF NOT EXISTS entities (
  tenant TEXT NOT NULL, sid INTEGER NOT NULL, entity TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_ent ON entities(tenant, entity);

CREATE TABLE IF NOT EXISTS decisions (
  tenant TEXT NOT NULL, sid INTEGER NOT NULL, routed INTEGER, latency INTEGER,
  PRIMARY KEY (tenant, sid)
);

CREATE TABLE IF NOT EXISTS outcomes (
  tenant TEXT NOT NULL, oid INTEGER NOT NULL, tick INTEGER, loss REAL,
  PRIMARY KEY (tenant, oid)
);

CREATE TABLE IF NOT EXISTS outcome_entities (
  tenant TEXT NOT NULL, oid INTEGER NOT NULL, entity TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_oent ON outcome_entities(tenant, oid);

CREATE TABLE IF NOT EXISTS links (
  tenant TEXT NOT NULL, oid INTEGER NOT NULL, sid INTEGER NOT NULL, kappa REAL,
  PRIMARY KEY (tenant, oid, sid)
);
CREATE TABLE IF NOT EXISTS placebo_links (
  tenant TEXT NOT NULL, oid INTEGER NOT NULL, sid INTEGER NOT NULL, kappa REAL,
  PRIMARY KEY (tenant, oid, sid)
);

-- published ledger, recomputed by the estimator worker
CREATE TABLE IF NOT EXISTS ledger (
  tenant TEXT NOT NULL, tid TEXT NOT NULL, tier TEXT, est REAL,
  lo REAL, hi REAL, n_routed INTEGER, n_supp INTEGER, note TEXT,
  updated REAL,
  PRIMARY KEY (tenant, tid)
);
"""


class Database:
    def __init__(self, path="umbra.db"):
        fresh = not os.path.exists(path)
        self.path = path
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.db.commit()
        self.lock = threading.Lock()
        self.fresh = fresh

    # --- tenants ----------------------------------------------------------

    def create_tenant(self, name, vertical=""):
        tid = secrets.token_hex(4)
        key = "umb_" + secrets.token_urlsafe(24)
        with self.lock:
            self.db.execute("INSERT INTO tenants VALUES (?,?,?,?,?)",
                            (tid, name, key, vertical, time.time()))
            self.db.commit()
        return {"tenant_id": tid, "name": name, "vertical": vertical,
                "api_key": key}

    def tenant_by_key(self, key):
        r = self.db.execute(
            "SELECT tid, name, vertical FROM tenants WHERE api_key=?",
            (key,)).fetchone()
        return None if r is None else {"tenant_id": r[0], "name": r[1],
                                       "vertical": r[2]}

    def tenants(self):
        q = """
        SELECT t.tid, t.name, t.vertical, t.created,
               (SELECT COUNT(*) FROM decisions d WHERE d.tenant=t.tid),
               (SELECT COUNT(*) FROM decisions d WHERE d.tenant=t.tid AND d.routed=0),
               (SELECT COUNT(*) FROM outcomes o WHERE o.tenant=t.tid),
               (SELECT COALESCE(SUM(loss),0) FROM outcomes o WHERE o.tenant=t.tid)
        FROM tenants t ORDER BY t.created
        """
        return [{"tenant_id": a, "name": b, "vertical": c, "created": d,
                 "signals": e, "suppressed": f, "outcomes": g, "loss": h}
                for a, b, c, d, e, f, g, h in self.db.execute(q)]

    # --- fleet prior ------------------------------------------------------

    def fleet_prior(self, exclude=None):
        """Pooled regret per signal TYPE across every tenant.

        This is what a brand-new tenant bids on before it has any data. Note
        what crosses the boundary: a type name, a latency, a loss magnitude.
        No entities, no payloads, no tenant identity. Coordination without
        integration - the same shape as a trust zone.
        """
        q = """SELECT tid, AVG(est), COUNT(*) FROM ledger
               WHERE est IS NOT NULL AND tenant != ? GROUP BY tid"""
        rows = self.db.execute(q, (exclude or "",)).fetchall()
        return {tid: {"est": round(avg, 2), "tenants": n} for tid, avg, n in rows}

    def lane(self, tenant):
        return TenantLane(self, tenant)


class TenantLane:
    """Every query here is bound to one tenant. There is no method that can
    read another tenant's rows, which is the point."""

    def __init__(self, database, tenant):
        self.d = database
        self.db = database.db
        self.t = tenant
        self._ent = {}

    # --- writes -----------------------------------------------------------

    def add_signals(self, batch):
        with self.d.lock:
            self.db.executemany(
                "INSERT OR IGNORE INTO signals VALUES (?,?,?,?,?,?)",
                [(self.t, s["sid"], s["tick"], s["type"], s["merit"],
                  s.get("deadline", s["tick"])) for s in batch])
            self.db.executemany(
                "INSERT INTO entities VALUES (?,?,?)",
                [(self.t, s["sid"], e) for s in batch for e in s["entities"]])
            self.db.executemany(
                "INSERT OR IGNORE INTO decisions VALUES (?,?,0,NULL)",
                [(self.t, s["sid"]) for s in batch])
        for s in batch:
            self._ent[s["sid"]] = len(set(s["entities"]))

    def mark_routed(self, pairs):
        """pairs: (sid, latency)"""
        with self.d.lock:
            self.db.executemany(
                "UPDATE decisions SET routed=1, latency=? "
                "WHERE tenant=? AND sid=?",
                [(lat, self.t, sid) for sid, lat in pairs])

    def add_outcome(self, oid, tick, loss, entities):
        with self.d.lock:
            self.db.execute("INSERT OR IGNORE INTO outcomes VALUES (?,?,?,?)",
                            (self.t, oid, tick, loss))
            self.db.executemany("INSERT INTO outcome_entities VALUES (?,?,?)",
                                [(self.t, oid, e) for e in set(entities)])

    def link(self, oid, rows, table="links"):
        with self.d.lock:
            self.db.executemany(
                "INSERT OR REPLACE INTO {} VALUES (?,?,?,?)".format(table),
                [(self.t, oid, sid, k) for sid, k in rows])

    def clear_links(self, table):
        with self.d.lock:
            self.db.execute("DELETE FROM {} WHERE tenant=?".format(table),
                            (self.t,))

    def commit(self):
        with self.d.lock:
            self.db.commit()

    def publish(self, rows):
        now = time.time()
        with self.d.lock:
            self.db.executemany(
                "INSERT OR REPLACE INTO ledger VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(self.t, r["tid"], r["tier"], r["est"], r.get("lo"),
                  r.get("hi"), r["n_routed"], r["n_supp"], r["note"], now)
                 for r in rows])
            self.db.commit()

    # --- reads used by attribution / estimator ----------------------------

    def recall(self, entities, lo, hi):
        q = """
        SELECT s.sid, s.tid, s.tick, COUNT(DISTINCT e.entity)
        FROM entities e JOIN signals s ON s.sid=e.sid AND s.tenant=e.tenant
        WHERE e.tenant=? AND e.entity IN ({}) AND s.tick BETWEEN ? AND ?
        GROUP BY s.sid
        """.format(",".join("?" * len(entities)))
        return self.db.execute(q, [self.t] + list(entities) + [lo, hi]).fetchall()

    def n_entities(self, sid):
        if sid not in self._ent:
            r = self.db.execute(
                "SELECT COUNT(DISTINCT entity) FROM entities "
                "WHERE tenant=? AND sid=?", (self.t, sid)).fetchone()
            self._ent[sid] = r[0] or 1
        return self._ent[sid]

    def observations(self, table="links"):
        q = """
        SELECT s.tid, d.routed, s.merit, COALESCE(SUM(o.loss*l.kappa),0.0)
        FROM signals s
        JOIN decisions d ON d.sid=s.sid AND d.tenant=s.tenant
        LEFT JOIN {} l   ON l.sid=s.sid AND l.tenant=s.tenant
        LEFT JOIN outcomes o ON o.oid=l.oid AND o.tenant=l.tenant
        WHERE s.tenant=?
        GROUP BY s.sid
        """.format(table)
        return self.db.execute(q, (self.t,)).fetchall()

    def outcomes(self):
        return self.db.execute(
            "SELECT oid, tick, loss FROM outcomes WHERE tenant=? ORDER BY oid",
            (self.t,)).fetchall()

    def outcome_entities(self, oid):
        return [r[0] for r in self.db.execute(
            "SELECT entity FROM outcome_entities WHERE tenant=? AND oid=?",
            (self.t, oid))]

    def ledger(self):
        q = """SELECT tid, tier, est, lo, hi, n_routed, n_supp, note, updated
               FROM ledger WHERE tenant=? ORDER BY
               CASE WHEN est IS NULL THEN 1 ELSE 0 END, est DESC"""
        return [{"tid": a, "tier": b, "est": c, "lo": d, "hi": e,
                 "n_routed": f, "n_supp": g, "note": h, "updated": i}
                for a, b, c, d, e, f, g, h, i in self.db.execute(q, (self.t,))]

    def stats(self):
        r = self.db.execute(
            "SELECT COUNT(*), SUM(routed=0) FROM decisions WHERE tenant=?",
            (self.t,)).fetchone()
        o = self.db.execute(
            "SELECT COUNT(*), COALESCE(SUM(loss),0) FROM outcomes WHERE tenant=?",
            (self.t,)).fetchone()
        return {"signals": r[0] or 0, "suppressed": r[1] or 0,
                "outcomes": o[0] or 0, "loss": round(o[1] or 0, 2)}
