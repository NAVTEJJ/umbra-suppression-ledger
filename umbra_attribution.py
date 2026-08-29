"""Backward attribution: link an outcome to the suppressed signals that could
have prevented it.

Two stages - a dumb entity-overlap recall, then kappa scoring. Loss is split
across candidates by normalised kappa, otherwise one big incident inflates
every signal it touches and the ledger just tracks incident size.
"""


def kappa(shared, n_sig, n_out):
    union = n_sig + n_out - shared
    return shared / union if union else 0.0


def attribute(lane, outcomes, window, table="links", forward=False):
    """forward=True runs the same machinery in the wrong temporal direction.
    Used as a placebo - see placebo() below."""
    linked = {}
    for o in outcomes:
        ents = sorted(set(o.entities))
        if forward:
            lo, hi = o.tick + 1, o.tick + 1 + window
        else:
            lo, hi = max(0, o.tick - window), o.tick

        cands = []
        for sid, tid, stick, hits in lane.recall(ents, lo, hi):
            k = kappa(hits, lane.n_entities(sid), len(ents))
            if k >= 0.05:
                cands.append((sid, tid, k))

        tot = sum(c[2] for c in cands)
        if not tot:
            linked[o.oid] = []
            continue
        rows = [(sid, tid, k / tot) for sid, tid, k in cands]
        lane.link(o.oid, [(sid, k) for sid, _, k in rows], table)
        linked[o.oid] = sorted(rows, key=lambda r: -r[2])
    lane.commit()
    return linked


def placebo(lane, outcomes, window, estimate_fn):
    """Point attribution forward in time instead of backward and re-estimate.

    Signals that arrive after an outcome cannot have caused it, so every regret
    figure here should sit near zero. If it doesn't, the window logic is
    leaking and none of the real numbers can be trusted.
    """
    lane.clear_links("placebo_links")
    attribute(lane, outcomes, window, table="placebo_links", forward=True)
    rows = estimate_fn(lane.observations("placebo_links"))
    ests = [abs(r["est"]) for r in rows if r["est"] is not None]
    return {
        "n_types": len(ests),
        "max_abs_regret": round(max(ests), 2) if ests else 0.0,
        "mean_abs_regret": round(sum(ests) / len(ests), 2) if ests else 0.0,
    }
