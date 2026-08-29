"""Drives a tenant against the live Umbra API.

This is the part that makes the demo a product demo rather than a simulation:
the router lives out here, Umbra lives over HTTP, and the only thing crossing
the boundary is the three-endpoint contract any real router could implement.

    python umbra_client.py --name "Meridian Health" --router baseline
    python umbra_client.py --name "Northwind Freight" --router umbra --ticks 300
"""

import argparse
import json
import urllib.error
import urllib.request

import umbra_sim as sim
import umbra_router as rt

API = "http://127.0.0.1:8000"


def call(method, path, body=None, key=None):
    req = urllib.request.Request(
        API + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 **({"X-Umbra-Key": key} if key else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raise SystemExit("{} {} -> {} {}".format(
            method, path, e.code, e.read().decode()[:300]))
    except urllib.error.URLError:
        raise SystemExit("can't reach {} - is the service running?\n"
                         "  uvicorn umbra_service:app --port 8000".format(API))


class ApiRouter:
    """Wraps a local routing policy and reports every decision to Umbra.

    In `umbra` mode it also pulls the bid table and routes on price instead of
    urgency. That pull is the whole integration: one GET, and a router that
    used to sort by urgency now sorts by what ignoring things costs.
    """

    def __init__(self, key, mode):
        self.key = key
        self.mode = mode
        self.inner = rt.Baseline() if mode == "baseline" else rt.Learned()
        if mode == "umbra":
            self.refresh()

    def refresh(self):
        if self.mode != "umbra":
            return
        prices = {b["type"]: b["bid"] for b in call("GET", "/v1/bids", key=self.key)
                  if b.get("bid") is not None}
        self.inner.prices = prices
        return prices

    def choose(self, tick, pool, k):
        chosen = self.inner.choose(tick, pool, k)
        call("POST", "/v1/decisions", {
            "tick": tick,
            "routed": [s.sid for s in chosen],
            "candidates": [{"sid": s.sid, "type": s.tid, "merit": s.merit,
                            "entities": list(s.entities), "tick": s.tick,
                            "deadline": s.deadline} for s in pool],
        }, key=self.key)
        return chosen


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--vertical", default="")
    ap.add_argument("--router", choices=["baseline", "umbra"], default="baseline")
    ap.add_argument("--ticks", type=int, default=sim.N_TICKS)
    ap.add_argument("--key", help="reuse an existing tenant key")
    a = ap.parse_args()

    key = a.key
    if not key:
        t = call("POST", "/v1/tenants", {"name": a.name, "vertical": a.vertical})
        key = t["api_key"]
        print("tenant {}  {}".format(t["tenant_id"], t["name"]))
        print("key    {}".format(key))

    world = sim.build()
    world.ticks = world.ticks[:a.ticks]
    router = ApiRouter(key, a.router)
    if a.router == "umbra":
        p = router.refresh()
        print("bids   {} priced type(s) at start".format(len(p)))

    ep = sim.Episode(world)
    sent = [0]

    def on_tick(tick, chosen, n_supp, fired, pool):
        for o in fired:
            call("POST", "/v1/outcomes", {
                "oid": o.oid, "tick": o.tick, "loss": o.loss,
                "entities": list(o.entities)}, key=key)
            sent[0] += 1
        if tick and tick % 100 == 0:
            router.refresh()
            print("  tick {:>4}  loss {:>14,.0f}  outcomes {}".format(
                tick, ep.cum_loss[-1], sent[0]))

    ep.run(router, on_tick=on_tick)

    call("POST", "/v1/rebuild", key=key)
    print("done   {} ticks, {} outcomes, loss {:,.0f}".format(
        a.ticks, sent[0], ep.cum_loss[-1]))
    print("ledger {}/v1/ledger  (X-Umbra-Key: {})".format(API, key))


if __name__ == "__main__":
    main()
