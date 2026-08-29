"""Shadow lane. Append-only log + entity index on stdlib sqlite3.

Retention in prod would be: payloads roll off at 90 days, (type, latency, loss)
tuples kept forever since that's all the estimator reads.
"""

import sqlite3

SCHEMA = """
CREATE TABLE signals (
  sid INTEGER PRIMARY KEY, tick INTEGER, tid TEXT, merit REAL, deadline INTEGER
);
CREATE TABLE entities (sid INTEGER, entity TEXT);
CREATE INDEX ix_ent ON entities(entity);
CREATE INDEX ix_sig_tick ON signals(tick);

CREATE TABLE decisions (
  sid INTEGER PRIMARY KEY, routed INTEGER, latency INTEGER
);

CREATE TABLE outcomes (oid INTEGER PRIMARY KEY, tick INTEGER, loss REAL);
CREATE TABLE outcome_entities (oid INTEGER, entity TEXT);
CREATE INDEX ix_oent ON outcome_entities(entity);

CREATE TABLE links (oid INTEGER, sid INTEGER, kappa REAL, PRIMARY KEY (oid, sid));
"""


class ShadowLane:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)
        self._ent_count = {}

    def add_signals(self, batch):
        self.db.executemany(
            "INSERT OR IGNORE INTO signals VALUES (?,?,?,?,?)",
            [(s.sid, s.tick, s.tid, s.merit, s.deadline) for s in batch])
        self.db.executemany(
            "INSERT INTO entities VALUES (?,?)",
            [(s.sid, e) for s in batch for e in s.entities])
        self.db.executemany(
            "INSERT OR IGNORE INTO decisions VALUES (?,0,NULL)",
            [(s.sid,) for s in batch])
        for s in batch:
            self._ent_count[s.sid] = len(set(s.entities))

    def mark_routed(self, signals, tick):
        self.db.executemany(
            "UPDATE decisions SET routed=1, latency=? WHERE sid=?",
            [(tick - s.tick, s.sid) for s in signals])

    def add_outcome(self, o):
        self.db.execute("INSERT OR IGNORE INTO outcomes VALUES (?,?,?)",
                        (o.oid, o.tick, o.loss))
        self.db.executemany("INSERT INTO outcome_entities VALUES (?,?)",
                            [(o.oid, e) for e in set(o.entities)])

    def commit(self):
        self.db.commit()

    def link(self, oid, rows, table="links"):
        self.db.executemany(
            "INSERT OR REPLACE INTO {} VALUES (?,?,?)".format(table),
            [(oid, sid, k) for sid, k in rows])

    def clear_links(self, table):
        self.db.execute("CREATE TABLE IF NOT EXISTS {} "
                        "(oid INTEGER, sid INTEGER, kappa REAL, "
                        "PRIMARY KEY (oid, sid))".format(table))
        self.db.execute("DELETE FROM {}".format(table))

    def recall(self, entities, lo, hi):
        q = """
        SELECT s.sid, s.tid, s.tick, COUNT(DISTINCT e.entity)
        FROM entities e JOIN signals s ON s.sid = e.sid
        WHERE e.entity IN ({}) AND s.tick BETWEEN ? AND ?
        GROUP BY s.sid
        """.format(",".join("?" * len(entities)))
        return self.db.execute(q, list(entities) + [lo, hi]).fetchall()

    def n_entities(self, sid):
        return self._ent_count.get(sid, 1)

    def observations(self, links_table="links"):
        # one row per signal: was it routed, and how much loss got pinned on it
        q = """
        SELECT s.tid, d.routed, s.merit, COALESCE(SUM(o.loss * l.kappa), 0.0)
        FROM signals s
        JOIN decisions d ON d.sid = s.sid
        LEFT JOIN {} l ON l.sid = s.sid
        LEFT JOIN outcomes o ON o.oid = l.oid
        GROUP BY s.sid
        """.format(links_table)
        return self.db.execute(q).fetchall()

    def n_suppressed(self):
        return self.db.execute(
            "SELECT COUNT(*) FROM decisions WHERE routed=0").fetchone()[0]
