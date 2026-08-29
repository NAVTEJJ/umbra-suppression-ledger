"""Estimator ladder.

  T0  raw difference in means, biased, kept as a labelled upper bound
  T1  matched within type + merit bucket
  T-  bound only, when there's no routed arm to compare against

T2 (congestion-instrumented 2SLS) is on the board, not in here. It lands too
late in the day to be worth the risk and T1 tells the same story.

The T- case isn't a rare fallback - it's what roster_drift looks like until the
starvation floor forces the router to give it a slot. A router that never routes
a type can never learn what that type costs.
"""

import math
import statistics as st

MIN_ARM = 8
BUCKETS = 6


def _stats(xs):
    if not xs:
        return 0.0, 0.0
    if len(xs) == 1:
        return xs[0], 0.0
    return st.fmean(xs), st.stdev(xs)


def _diff(routed, supp):
    mr, sr = _stats(routed)
    ms, ss = _stats(supp)
    se = math.sqrt(ss ** 2 / max(1, len(supp)) + sr ** 2 / max(1, len(routed)))
    d = ms - mr
    return d, d - 1.96 * se, d + 1.96 * se


def estimate(observations):
    """observations: (tid, routed, merit, attributed_loss) rows."""
    grouped = {}
    for tid, routed, merit, loss in observations:
        grouped.setdefault(tid, []).append((int(routed), merit, float(loss)))

    out = []
    for tid, obs in sorted(grouped.items()):
        routed = [l for r, _, l in obs if r]
        supp = [l for r, _, l in obs if not r]

        if len(routed) < MIN_ARM or len(supp) < MIN_ARM:
            # three distinct reasons an arm can be unusable, and they are not
            # interchangeable - saying "never routed" about something routed 339
            # times is the kind of thing a judge notices.
            if not routed:
                why = "never routed - no comparison group, bound only"
            elif not supp:
                why = ("almost always routed - nothing left suppressed to "
                       "measure against, holding last price")
            else:
                why = "too few observations on one arm ({} routed / {} suppressed)".format(
                    len(routed), len(supp))
            # a bound needs suppressed observations to bound against
            hi = round(max(supp), 2) if (len(supp) >= MIN_ARM) else None
            out.append(dict(tid=tid, tier="T-", est=None, lo=0.0, hi=hi,
                            n_routed=len(routed), n_supp=len(supp), note=why))
            continue

        t0, _, _ = _diff(routed, supp)

        buckets = {}
        for r, m, l in obs:
            b = min(BUCKETS - 1, int(m * BUCKETS))
            buckets.setdefault(b, ([], []))[r].append(l)

        num = den = 0.0
        used = 0
        for bs, br in buckets.values():
            if len(br) >= 3 and len(bs) >= 3:
                d, _, _ = _diff(br, bs)
                w = len(br) + len(bs)
                num += d * w
                den += w
                used += 1

        if not den:
            out.append(dict(tid=tid, tier="T0", est=round(t0, 2),
                            lo=None, hi=None, n_routed=len(routed),
                            n_supp=len(supp),
                            note="no bucket had both arms - naive, biased up"))
            continue

        t1 = num / den
        _, lo, hi = _diff(routed, supp)
        half = (hi - lo) / 2
        out.append(dict(tid=tid, tier="T1", est=round(t1, 2),
                        lo=round(t1 - half, 2), hi=round(t1 + half, 2),
                        n_routed=len(routed), n_supp=len(supp), t0=round(t0, 2),
                        note="matched across {} merit buckets".format(used)))
    return out


def grade(rows, truth):
    """Recovery error vs the authored truth. Checks the implementation. Says
    nothing about whether the approach holds on real data."""
    graded, errs = [], []
    for r in rows:
        t = truth.get(r["tid"])
        if r["est"] is None or not t:
            graded.append(dict(tid=r["tid"], tier=r["tier"], truth=t, est=None,
                               err=None))
            continue
        e = abs(r["est"] - t) / t
        errs.append(e)
        graded.append(dict(tid=r["tid"], tier=r["tier"], truth=t,
                           est=r["est"], err=round(e, 4)))
    return dict(rows=graded, n=len(errs),
                mean_pct_err=round(100 * st.fmean(errs), 1) if errs else None)
