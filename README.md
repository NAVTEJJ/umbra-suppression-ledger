# Umbra

**A suppression ledger for attention routers.**

Built for the Signal Labs AI HackDay, Hyderabad, 29 August 2026. Track: Platform & SaaS.

---

## The problem

Every alerting system on earth shows you a handful of things and hides the rest.
Enterprise attention infrastructure makes that explicit: a hard budget of seven
active signals per decision-maker, with roughly 95% of everything else
suppressed.

When the system shows you the wrong thing, you find out. The alert fires, someone
looks, it was nothing, and the ranking gets tuned.

**When it hides the right thing, you never find out.** The loss lands three weeks
later in a different department, in a different system, owned by a different VP.
Nothing connects it back to the signal that sat unread in a queue. There is no
alert for the alert you didn't get.

So an attention router optimises hard against the errors it can observe and stays
permanently blind to the ones it can't — and suppression error is, by
construction, the invisible kind.

Umbra measures it.

## What it does

Keep every suppressed signal in a shadow lane with its decay clock running. When
an outcome arrives carrying a loss, replay that lane backwards and work out which
of the hidden signals it overlaps. Turn that into a price per signal type. Feed
the price back so the router bids on cost-of-ignoring instead of urgency.

Three endpoints are the entire integration surface:

| | |
|---|---|
| `POST /v1/decisions` | your router reports one tick: every candidate it saw, and which got slots |
| `POST /v1/outcomes` | something went wrong and cost money |
| `GET /v1/bids` | what each signal type is worth — route on this instead of urgency |

Everything else (`/v1/tenants`, `/v1/ledger`, `/v1/stats`, `/v1/fleet`,
`/v1/rebuild`, `/health`) is convenience.

## Quickstart

Python 3.11. Only FastAPI and uvicorn are needed for the service; the analysis
engine is pure standard library.

```bash
pip install fastapi uvicorn

# terminal 1
python -m uvicorn umbra_service:app --port 8000

# terminal 2 — builds three tenants, takes about four minutes
python seed_demo.py
```

Then:

| | |
|---|---|
| `127.0.0.1:8000/` | tenant console |
| `127.0.0.1:8000/docs` | live OpenAPI docs |
| `127.0.0.1:8000/board` | architecture |
| `127.0.0.1:8000/evidence` | evidence harness (run `python run.py` first) |

On Windows, `START_DEMO.ps1` does all of the above and opens the tabs.

## What the demo shows

`seed_demo.py` builds three tenants against a simulated health plan.

**Meridian Health** runs a plain urgency router for 150 ticks: 2,292 signals,
1,242 suppressed, ₹7.76 Cr in losses. Its ledger prices three signal types and
refuses to price the rest. The row that matters:

```
roster_drift   T-   routed 0   suppressed 366   bound ≤ ₹3,48,288
               "never routed - no comparison group, bound only"
```

366 times that signal was a candidate. Zero times it got a slot. So the system
declines to give a number and says why. **You cannot price what you never route.**

**Northwind Freight** runs the identical world on Umbra bids and books
₹6.32 Cr — 18.5% lower.

**Cortex Logistics** signs up and sends nothing. Its bid table is already
populated, every row marked `fleet`, including roster drift at ₹1,52,779 —
learned from a tenant it has never met. What crossed between them was a type name
and a loss magnitude. No entities, no payloads, no tenant identity.

## The evidence harness

The service can never grade itself. In production nobody observes the
counterfactual, which is the entire reason this problem exists.

So `run.py` builds a world where the answer *is* known — it authors the harm
values, so it can compute the true cost of suppressing each type — then runs both
routers against it and grades the estimator against that truth.

```bash
python run.py && start demo.html
```

```
baseline loss    ₹27.6 Cr
umbra loss       ₹10.8 Cr        60.8% lower
recovery error   3.9%            estimate vs authored truth, 6 types
placebo          ₹1,095 max      vs real regret in the tens of thousands
```

The trace is byte-identical across runs, including under different
`PYTHONHASHSEED` values.

**Be precise about what this proves.** It validates the *implementation*, not the
*identification*. We authored the world, so of course we can recover it. On real
data the first deliverable is the diagnostic suite, not the number.

## Architecture

```
candidates ──► your router (k=7) ──┬──► 7 routed ──► outcome
                    ▲              │                    │
                    │              └──► shadow lane     │ loss
                    │                        │          ▼
                    │                        └────► attribution
                    │                                   │
                    └────── regret-priced bids ◄──── regret ledger
```

Three commitments:

- **Never in the critical path.** Writes are fire-and-forget. Umbra cannot delay
  a signal reaching a human. An attention auditor that adds latency to attention
  is a self-defeating object.
- **Replay, not streaming.** Attribution runs off the log, batched, idempotent on
  outcome id. The service can be down for an hour and lose nothing.
- **Degrades to identity.** Delete the advisory edge and you have exactly the
  router you had before, plus an audit trail. Unpriced types fall back to your
  own ordering, never to zero.

## The estimator ladder

Every ledger row carries the tier that produced it and the reason it landed there.

| tier | method | needs |
|---|---|---|
| T0 | difference in means | nothing — biased, labelled as such |
| T1 | matched within type and merit bucket | selection runs through observed merit |
| T2 | 2SLS instrumented on tick congestion | **not built** — designed only |
| T− | bound, or nothing | either arm too thin |

T2 is deliberately absent. T1 plus an honest bound tells the same story, and the
diagnostic discipline is what earns credibility, not which estimator ran.

The `T−` case is not a rare fallback. It is what `roster_drift` looks like for as
long as the router refuses to route it — and it is why the **starvation floor**
is a hard constraint rather than a nicety. One slot is reserved for whatever has
been shut out longest. That produces the first routed observations, which is the
only thing that lets the estimator say anything at all. Forced exploration priced
as a business rule instead of an epsilon.

## Three bugs worth reading about

Found by running it, not by reading it.

**The starvation clock survived across episodes.** `last_routed` was never reset,
so at tick 0 of every episode after the first, `tick - last` went negative,
nothing ever looked overdue, and the floor silently stopped firing. The signal
types that needed forced exploration most stayed permanently unmeasurable.

**Accumulating regret CFR-style breaks here.** Once a type is being routed
properly its suppressed arm empties, the estimator correctly returns `T−`, and
its accumulator freezes at its last value while every still-suppressed type keeps
climbing past it. By epoch seven the router dropped the one type it had actually
fixed and losses snapped back from ₹10.8 Cr to ₹25.6 Cr. Holding the last valid
price is the honest read: we priced it, we act on it, and we cannot re-measure
something we no longer suppress.

**`min()` over an unsorted set is not deterministic.** Python randomises string
hashing per process, so starvation ties broke differently on every run and three
consecutive runs produced three different traces. Rehearsing a demo on that is
pointless.

## Files

```
umbra_service.py       FastAPI app — the product
umbra_db.py            multi-tenant storage, isolation enforced in the query layer
console.html           tenant console served at /
board.html             architecture, served at /board
umbra_client.py        a router that integrates over HTTP
seed_demo.py           builds the three-tenant demo state
demo_live.py           one-command live integration, self-cleaning
reset_cortex.py        restores the cold-start tenant to zero

umbra_sim.py           scripted world + episode loop
umbra_store.py         single-tenant shadow lane
umbra_attribution.py   backward attribution + placebo diagnostic
umbra_estimator.py     the ladder
umbra_router.py        baseline + regret-bidding routers
run.py                 evidence harness → trace.json + demo.html
demo_template.html     replay UI
```

## Limits, stated plainly

- All data is synthetic. The recovery error grades the implementation, not the
  identification strategy.
- `GET /v1/fleet` is unauthenticated by design, as the trust-zone demonstration.
  In production it would sit behind a key like everything else; the point is that
  the *shape* of what crosses is safe even when the endpoint isn't.
- The fleet prior is a flat average. Hierarchical shrinkage is designed, not built.
- The learned router applies the CFR update rule to a one-shot allocation. It is
  not a full solver over information sets.
- Attribution recall is an entity-overlap join. Fine into the millions of shadow
  signals; past that it wants an approximate index and window partitioning.

## Licence

MIT.
