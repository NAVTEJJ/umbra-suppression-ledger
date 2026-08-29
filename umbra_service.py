"""Umbra API.

An attention router posts what it chose and what it suppressed. When something
goes wrong it posts the loss. Umbra works out what the suppressed signals were
worth and hands back a bid table for the next round of slots.

    uvicorn umbra_service:app --port 8000

Auth is an API key per tenant in X-Umbra-Key. Every query is bound to that
tenant; there is no code path from one tenant's key to another's rows.
"""

import threading
import time
from types import SimpleNamespace

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

import umbra_attribution as attr
import umbra_estimator as est
import umbra_db

ATTR_WINDOW = 14
REESTIMATE_EVERY = 25          # outcomes between ledger rebuilds

db = umbra_db.Database()
app = FastAPI(title="Umbra", version="0.1",
              description="Suppression ledger for attention routers.")

_pending = {}                  # tenant -> outcomes since last rebuild
_lock = threading.Lock()


# --- request models ---------------------------------------------------------

class SignalIn(BaseModel):
    sid: int
    type: str
    merit: float = 0.5
    entities: list[str] = []
    deadline: int | None = None
    tick: int = 0


class DecisionIn(BaseModel):
    tick: int
    routed: list[int] = Field(default_factory=list, description="sids given a slot")
    candidates: list[SignalIn] = Field(default_factory=list)


class OutcomeIn(BaseModel):
    oid: int
    tick: int
    loss: float
    entities: list[str] = []


class TenantIn(BaseModel):
    name: str
    vertical: str = ""


# --- auth -------------------------------------------------------------------

def tenant_of(key):
    if not key:
        raise HTTPException(401, "missing X-Umbra-Key")
    t = db.tenant_by_key(key)
    if not t:
        raise HTTPException(401, "unknown api key")
    return t


# --- estimation -------------------------------------------------------------

def rebuild(tenant):
    """Replay attribution over this tenant's shadow lane and republish the
    ledger. Runs off the log, so it is safe to call late, twice, or never."""
    lane = db.lane(tenant)
    outs = [SimpleNamespace(oid=o, tick=t, loss=l,
                            entities=lane.outcome_entities(o))
            for o, t, l in lane.outcomes()]
    if not outs:
        return []
    attr.attribute(lane, outs, ATTR_WINDOW)
    rows = est.estimate(lane.observations())
    lane.publish(rows)
    return rows


def bids_for(tenant):
    """Priced bids, falling back to the fleet prior for types this tenant has
    never been able to measure. Source is labelled on every row so nobody
    mistakes a borrowed number for their own."""
    lane = db.lane(tenant)
    own = {r["tid"]: r for r in lane.ledger()}
    fleet = db.fleet_prior(exclude=tenant)
    out = []
    for tid in sorted(set(own) | set(fleet)):
        r = own.get(tid)
        if r and r["est"] is not None:
            out.append({"type": tid, "bid": r["est"], "source": "own",
                        "tier": r["tier"], "n_routed": r["n_routed"],
                        "n_supp": r["n_supp"]})
        elif tid in fleet:
            out.append({"type": tid, "bid": fleet[tid]["est"], "source": "fleet",
                        "tier": "prior",
                        "note": "borrowed from {} tenant(s); no local estimate"
                                .format(fleet[tid]["tenants"])})
        else:
            out.append({"type": tid, "bid": None, "source": "none",
                        "tier": r["tier"] if r else "T-",
                        "note": r["note"] if r else "no data"})
    out.sort(key=lambda b: (b["bid"] is None, -(b["bid"] or 0)))
    return out


# --- endpoints --------------------------------------------------------------

@app.post("/v1/tenants", tags=["tenants"])
def create_tenant(body: TenantIn):
    """Self-serve signup. Returns the API key once; it is not retrievable."""
    return db.create_tenant(body.name, body.vertical)


@app.get("/v1/tenants", tags=["tenants"])
def list_tenants():
    """Fleet roster. Counts only, never another tenant's ledger."""
    return db.tenants()


@app.post("/v1/decisions", tags=["ingest"])
def post_decisions(body: DecisionIn, x_umbra_key: str = Header(None)):
    """A router reports one tick: every candidate it saw, and which got slots.

    Fire and forget. Umbra is never in the critical path of a signal reaching
    a human, so this does no estimation work.
    """
    t = tenant_of(x_umbra_key)["tenant_id"]
    lane = db.lane(t)
    if body.candidates:
        lane.add_signals([c.model_dump() for c in body.candidates])
    picked = set(body.routed)
    if picked:
        arrival = {c.sid: c.tick for c in body.candidates}
        lane.mark_routed([(sid, body.tick - arrival.get(sid, body.tick))
                          for sid in picked])
    lane.commit()
    return {"ok": True, "tick": body.tick,
            "suppressed": len(body.candidates) - len(picked)}


@app.post("/v1/outcomes", tags=["ingest"])
def post_outcome(body: OutcomeIn, x_umbra_key: str = Header(None)):
    """Something went wrong and it cost money. Triggers backward attribution."""
    t = tenant_of(x_umbra_key)["tenant_id"]
    lane = db.lane(t)
    lane.add_outcome(body.oid, body.tick, body.loss, body.entities)
    lane.commit()
    with _lock:
        _pending[t] = _pending.get(t, 0) + 1
        due = _pending[t] >= REESTIMATE_EVERY
        if due:
            _pending[t] = 0
    if due:
        rebuild(t)
    return {"ok": True, "oid": body.oid, "reestimated": due}


@app.get("/v1/bids", tags=["read"])
def get_bids(x_umbra_key: str = Header(None)):
    """What each signal type is worth. Feed this to your router instead of
    urgency and the slots clear as a market."""
    return bids_for(tenant_of(x_umbra_key)["tenant_id"])


@app.get("/v1/ledger", tags=["read"])
def get_ledger(x_umbra_key: str = Header(None)):
    t = tenant_of(x_umbra_key)["tenant_id"]
    return {"tenant": t, "rows": db.lane(t).ledger()}


@app.post("/v1/rebuild", tags=["read"])
def force_rebuild(x_umbra_key: str = Header(None)):
    t = tenant_of(x_umbra_key)["tenant_id"]
    return {"rows": rebuild(t)}


@app.get("/v1/stats", tags=["read"])
def get_stats(x_umbra_key: str = Header(None)):
    t = tenant_of(x_umbra_key)
    s = db.lane(t["tenant_id"]).stats()
    s["tenant"] = t
    return s


@app.get("/v1/fleet", tags=["read"])
def get_fleet():
    """The shared prior. Types, latencies and loss magnitudes only - no
    entities, no payloads, no tenant identity. It is what makes a brand-new
    tenant useful on day one."""
    return db.fleet_prior()


@app.get("/health", tags=["ops"])
def health():
    return {"ok": True, "tenants": len(db.tenants()), "ts": time.time()}


def _page(name):
    with open(name, encoding="utf-8") as f:
        return f.read()


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def console():
    return _page("console.html")


@app.get("/board", response_class=HTMLResponse, include_in_schema=False)
def board():
    """Architecture board. Served rather than opened off disk so every demo tab
    is a localhost URL and none of them go stale when the cwd changes."""
    return _page("board.html")


@app.get("/evidence", response_class=HTMLResponse, include_in_schema=False)
def evidence():
    """The single-tenant harness output, if run.py has been run."""
    return _page("demo.html")
