"""Builds the whole demo: runs both routers, attributes, estimates, grades,
and writes trace.json + demo.html.

Everything the demo shows is computed here and replayed from the trace. Nothing
is calculated live in the browser.

    python run.py
"""

import json
import os
import sys
import time

import umbra_sim as sim
import umbra_store as store
import umbra_attribution as attr
import umbra_estimator as est
import umbra_router as rt

HERE = os.path.dirname(os.path.abspath(__file__))
EPOCHS = 6


def play(world, router):
    """Run one episode and mirror everything into a fresh shadow lane."""
    lane = store.ShadowLane()
    ep = sim.Episode(world)
    if hasattr(router, "reset"):
        router.reset()
    per_tick = []

    def on_tick(tick, chosen, n_supp, fired, pool):
        lane.add_signals(world.ticks[tick])
        lane.mark_routed(chosen, tick)
        for o in fired:
            lane.add_outcome(o)
        per_tick.append({
            "routed": [[s.tid, s.merit] for s in chosen],
            "supp": n_supp,
            "pool": pool,
            "fired": [[o.cause_tid, round(o.loss)] for o in fired],
        })

    ep.run(router, on_tick=on_tick)
    lane.commit()
    return ep, lane, per_tick


def ledger_for(lane, ep):
    attr.attribute(lane, ep.outcomes, sim.ATTR_WINDOW)
    return est.estimate(lane.observations())


def slot_share(per_tick, tid):
    total = sum(len(t["routed"]) for t in per_tick)
    hits = sum(1 for t in per_tick for r in t["routed"] if r[0] == tid)
    return round(100.0 * hits / total, 1) if total else 0.0


def worst_missed(world, ep, tid):
    """Biggest single loss caused by a signal of this type that was never
    routed, plus how long it sat in the pool first. This is the 1:50 beat."""
    best = None
    for o in ep.outcomes:
        if o.cause_tid != tid:
            continue
        if best is None or o.loss > best.loss:
            best = o
    if not best:
        return None
    sig = next((s for b in world.ticks for s in b if s.sid == best.cause_sid), None)
    return {
        "loss": round(best.loss),
        "arrived": sig.tick,
        "expired": best.tick,
        "ticks_visible": best.tick - sig.tick,
        "merit": sig.merit,
    }


def main():
    t0 = time.time()
    world = sim.build()
    truth = sim.truth()

    print("phase 1  baseline")
    base_ep, base_lane, base_ticks = play(world, rt.Baseline())
    ledger_a = ledger_for(base_lane, base_ep)

    a_roster = next(r for r in ledger_a if r["tid"] == "roster_drift")
    print("         roster_drift ->", a_roster["tier"], a_roster["note"])
    print("         total loss   ->", f"{base_ep.cum_loss[-1]:,.0f}")

    print("phase 2  learning")
    prices = {r["tid"]: r["est"] for r in ledger_a if r["est"] is not None}
    router = rt.Learned(prices)
    epochs = []
    for e in range(EPOCHS):
        ep, lane, ticks = play(world, router)
        led = ledger_for(lane, ep)
        router.learn(led)
        epochs.append({
            "epoch": e + 1,
            "loss": round(ep.cum_loss[-1]),
            "roster_price": router.prices.get("roster_drift"),
            "roster_share": slot_share(ticks, "roster_drift"),
        })
        print("         epoch {}  loss {:>12,.0f}   roster share {:>5}%".format(
            e + 1, ep.cum_loss[-1], epochs[-1]["roster_share"]))

    print("phase 3  final run + diagnostics")
    learn_ep, learn_lane, learn_ticks = play(world, router)
    ledger_b = ledger_for(learn_lane, learn_ep)
    scored = est.grade(ledger_b, truth)
    pl = attr.placebo(learn_lane, learn_ep.outcomes, sim.ATTR_WINDOW, est.estimate)

    saved = base_ep.cum_loss[-1] - learn_ep.cum_loss[-1]
    pct = 100.0 * saved / base_ep.cum_loss[-1] if base_ep.cum_loss[-1] else 0

    print("         recovery err  {}%  over {} types".format(
        scored["mean_pct_err"], scored["n"]))
    print("         placebo max   {:,.0f}  (want ~0)".format(pl["max_abs_regret"]))
    print("         loss  {:,.0f} -> {:,.0f}   ({:.1f}% lower)".format(
        base_ep.cum_loss[-1], learn_ep.cum_loss[-1], pct))

    trace = {
        "meta": {
            "k": sim.K, "ticks": sim.N_TICKS, "epochs": EPOCHS,
            "built": time.strftime("%Y-%m-%d %H:%M"),
        },
        "types": {t.tid: {"label": t.label, "merit": t.merit, "window": t.window}
                  for t in sim.TYPES},
        "truth": truth,
        "baseline": {
            "cum": [round(x) for x in base_ep.cum_loss],
            "ticks": base_ticks,
            "share": slot_share(base_ticks, "roster_drift"),
            "missed": worst_missed(world, base_ep, "roster_drift"),
        },
        "learned": {
            "cum": [round(x) for x in learn_ep.cum_loss],
            "ticks": learn_ticks,
            "share": slot_share(learn_ticks, "roster_drift"),
        },
        "ledger_a": ledger_a,
        "ledger_b": ledger_b,
        "grade": scored,
        "placebo": pl,
        "epochs": epochs,
        "summary": {
            "base_loss": round(base_ep.cum_loss[-1]),
            "learned_loss": round(learn_ep.cum_loss[-1]),
            "pct_lower": round(pct, 1),
            "suppressed": base_lane.n_suppressed(),
        },
    }

    with open(os.path.join(HERE, "trace.json"), "w") as f:
        json.dump(trace, f, separators=(",", ":"))

    tpl_path = os.path.join(HERE, "demo_template.html")
    if os.path.exists(tpl_path):
        with open(tpl_path, encoding="utf-8") as f:
            tpl = f.read()
        html = tpl.replace("/*__TRACE__*/null", json.dumps(trace, separators=(",", ":")))
        with open(os.path.join(HERE, "demo.html"), "w", encoding="utf-8") as f:
            f.write(html)
        print("         wrote demo.html")
    else:
        print("         no template yet, trace.json only")

    print("done in {:.1f}s".format(time.time() - t0))


if __name__ == "__main__":
    sys.exit(main())
