"""Scripted world + episode runner. Seeded, so runs are reproducible."""

import random
from dataclasses import dataclass, field

K = 7
N_TICKS = 500
ATTR_WINDOW = 14
P_INCIDENT = 0.70


@dataclass(frozen=True)
class SignalType:
    tid: str
    label: str
    merit: float
    harm: int
    window: int
    weight: float
    pool: str


# merit is what a plain urgency router sorts on; harm is hidden from everything
# downstream. roster_drift inverts the two on purpose - low merit, huge harm.
TYPES = [
    SignalType("claims_spike",   "Claims volume spike",     0.84,  60_000,  4, 0.14, "facility"),
    SignalType("auth_backlog",   "Prior-auth backlog",      0.88,  40_000,  6, 0.16, "queue"),
    SignalType("net_latency",    "Network latency breach",  0.81,  25_000,  3, 0.13, "region"),
    SignalType("vendor_sla",     "Vendor SLA drift",        0.78,  30_000,  8, 0.11, "vendor"),
    SignalType("staffing_gap",   "Staffing gap forecast",   0.74,  55_000, 10, 0.10, "site"),
    SignalType("contract_drift", "Contract term drift",     0.71,  35_000, 12, 0.10, "contract"),
    SignalType("agent_errors",   "Agent error-rate climb",  0.68,  45_000,  5, 0.10, "agent"),
    SignalType("roster_drift",   "Provider roster drift",   0.34, 210_000,  9, 0.16, "provider"),
]

BY_ID = {t.tid: t for t in TYPES}


@dataclass
class Signal:
    sid: int
    tick: int
    tid: str
    merit: float
    entities: tuple
    deadline: int
    harm: int          # ground truth, routers never read this


@dataclass
class Outcome:
    oid: int
    tick: int
    loss: float
    entities: tuple
    cause_sid: int     # ground truth
    cause_tid: str


@dataclass
class World:
    ticks: list = field(default_factory=list)
    congestion: list = field(default_factory=list)


def _schedule(n):
    # hand-written arrival curve. quiet floor, a recurring end-of-cycle crunch,
    # one sustained surge around open enrolment.
    out = []
    for t in range(n):
        c = 13
        if t % 17 in (0, 1, 2):
            c += 12
        if 180 <= t < 205:
            c += 9
        if t % 53 == 0:
            c += 6
        out.append(c)
    return out


def build(seed=7):
    rng = random.Random(seed)
    w = World(congestion=_schedule(N_TICKS))
    weights = [t.weight for t in TYPES]
    sid = 0
    for tick in range(N_TICKS):
        batch = []
        for _ in range(w.congestion[tick]):
            st = rng.choices(TYPES, weights=weights, k=1)[0]
            merit = round(min(0.99, max(0.01, st.merit + rng.uniform(-0.035, 0.035))), 4)
            ents = tuple(f"{st.pool}:{rng.randrange(1000, 2600)}"
                         for _ in range(rng.randint(1, 2)))
            batch.append(Signal(sid, tick, st.tid, merit, ents,
                                tick + st.window, st.harm))
            sid += 1
        w.ticks.append(batch)
    return w


class Episode:
    """Runs a world against a router.

    A signal stays in the candidate pool until its deadline, so the router gets
    repeated chances to pick it up and latency is a real quantity.
    """

    def __init__(self, world, seed=11):
        self.w = world
        self.rng = random.Random(seed)
        self.routed_at = {}
        self.outcomes = []
        self.cum_loss = []

    def run(self, router, on_tick=None):
        total = 0.0
        live = []
        oid = 0
        for tick in range(len(self.w.ticks)):
            live.extend(self.w.ticks[tick])

            chosen = router.choose(tick, live, K)
            picked = {s.sid for s in chosen}
            for s in chosen:
                self.routed_at.setdefault(s.sid, tick)

            fired, still = [], []
            for s in live:
                if s.sid in picked:
                    continue
                if s.deadline > tick:
                    still.append(s)
                    continue
                if self.rng.random() > P_INCIDENT:
                    continue           # window closed, got lucky
                loss = round(s.harm * self.rng.uniform(0.75, 1.30), 2)
                noise = (f"noise:{self.rng.randrange(1, 300)}",)
                o = Outcome(oid, tick, loss, s.entities + noise, s.sid, s.tid)
                oid += 1
                self.outcomes.append(o)
                fired.append(o)
                total += loss

            n_supp = len(live) - len(picked)
            live = still
            self.cum_loss.append(round(total, 2))
            if on_tick:
                on_tick(tick, chosen, n_supp, fired, len(live))
        return self


def truth():
    """Expected cost of suppressing one instance, per type. Only knowable
    because we authored the world - this grades the implementation, not the
    identification strategy."""
    return {t.tid: round(P_INCIDENT * t.harm, 2) for t in TYPES}
