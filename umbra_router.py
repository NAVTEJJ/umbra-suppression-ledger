"""Routers.

Baseline is what everyone already has: sort by merit, take seven, forget the
rest.

Learned bids regret-of-suppression instead, and clears seven slots under two
constraints. The starvation floor is doing real work - it's the only reason a
type the baseline never routes ever produces the routed observations you need
to price it.
"""

CAP = 3            # max slots one type can take in a tick
STARVE_AFTER = 6   # ticks a type can go unrouted before it gets a reserved slot


class Baseline:
    name = "baseline"

    def choose(self, tick, pool, k):
        return sorted(pool, key=lambda s: -s.merit)[:k]


class Learned:
    """Regret-weighted allocation. The update rule is CFR's (accumulate
    positive regret, weight proportionally) applied to a one-shot allocation -
    not a full solver over information sets.
    """
    name = "learned"

    def __init__(self, prices=None):
        self.prices = dict(prices or {})
        self.last = {}

    def reset(self):
        # per-episode clock. cum/prices are what we learned and must survive,
        # but carrying `last` into the next episode leaves every type looking
        # freshly routed at tick 0 and quietly kills the starvation floor.
        self.last = {}

    def bid(self, s):
        p = self.prices.get(s.tid)
        if p is None:
            # unpriced, so fall back to the host's own ordering rather than zero.
            # this is what keeps roster_drift out of the slots until the
            # starvation floor produces the first observations of it.
            return s.merit * 1000.0
        return p

    def choose(self, tick, pool, k):
        ranked = sorted(pool, key=lambda s: -self.bid(s))
        picked, per_type, seen = [], {}, set()

        overdue = sorted(t for t in {s.tid for s in pool}
                         if tick - self.last.get(t, -9999) >= STARVE_AFTER)
        if overdue:
            # tie-break on tid, not set order. python randomises string hashing
            # per process, so an unsorted min() here picks a different starved
            # type on every run and the whole trace stops being reproducible.
            worst = min(overdue, key=lambda t: (self.last.get(t, -9999), t))
            for s in ranked:
                if s.tid == worst:
                    picked.append(s)
                    seen.add(s.sid)
                    per_type[s.tid] = 1
                    break

        for s in ranked:
            if len(picked) >= k:
                break
            if s.sid in seen or per_type.get(s.tid, 0) >= CAP:
                continue
            picked.append(s)
            seen.add(s.sid)
            per_type[s.tid] = per_type.get(s.tid, 0) + 1

        for s in picked:
            self.last[s.tid] = tick
        return picked

    def learn(self, ledger):
        """Carry the last valid price forward when a type goes unmeasurable.

        First cut of this accumulated positive regret across epochs, CFR-style.
        That breaks here: once a type is being routed properly its suppressed
        arm empties, the estimator correctly returns T-, and its accumulator
        freezes while every still-suppressed type keeps climbing past it. The
        router then drops the one type it had actually fixed. Holding the last
        good price is the honest read - we priced it, we act on it, and we
        can't re-measure something we no longer suppress.
        """
        for r in ledger:
            if r["est"] is not None:
                self.prices[r["tid"]] = r["est"]
