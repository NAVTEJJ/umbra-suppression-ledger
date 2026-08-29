"""Builds the demo state from an empty database.

    python seed_demo.py

Three tenants, in the order that tells the story:

  Meridian Health    runs a plain urgency router. Pays for the lesson.
  Northwind Freight  runs on Umbra bids. Pulls the prior Meridian generated.
  Cortex Logistics   signs up at the end and has never sent a single signal.
                     Its bid table is already populated, entirely from the
                     fleet. That is the cold-start story, and you can refresh
                     the console in front of the room to show it.

Nothing crosses between them except type names and loss magnitudes.
"""

import json
import subprocess
import sys
import urllib.error
import urllib.request

API = "http://127.0.0.1:8000"
TICKS = 150


def call(method, path, body=None, key=None):
    req = urllib.request.Request(
        API + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 **({"X-Umbra-Key": key} if key else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.URLError:
        sys.exit("can't reach {}\n  start it first:\n"
                 "  python -m uvicorn umbra_service:app --port 8000".format(API))


def client(name, vertical, router):
    print("\n--- {} ({}) ---".format(name, router))
    p = subprocess.run(
        [sys.executable, "umbra_client.py", "--name", name,
         "--vertical", vertical, "--router", router, "--ticks", str(TICKS)],
        capture_output=True, text=True)
    print(p.stdout.strip())
    if p.returncode:
        sys.exit(p.stderr.strip()[:600])
    for line in p.stdout.splitlines():
        if line.startswith("key "):
            return line.split()[-1]
    sys.exit("no key returned for " + name)


def main():
    h = call("GET", "/health")
    if h.get("tenants"):
        # seeding twice stacks a second set of tenants on top of the first, and
        # the second run scores better because it inherits the first run's fleet
        # prior. Two sets in the fleet panel looks broken and none of the numbers
        # match what you rehearsed.
        sys.exit(
            "Database already has {} tenant(s).\n"
            "  To keep them:  just run START_DEMO.ps1\n"
            "  To start over: stop uvicorn, delete umbra.db*, restart, re-run."
            .format(h["tenants"]))

    k1 = client("Meridian Health", "payer", "baseline")
    k2 = client("Northwind Freight", "logistics", "umbra")

    # signs up, sends nothing
    t3 = call("POST", "/v1/tenants",
              {"name": "Cortex Logistics", "vertical": "logistics"})
    k3 = t3["api_key"]

    print("\n" + "=" * 66)
    s1 = call("GET", "/v1/stats", key=k1)
    s2 = call("GET", "/v1/stats", key=k2)
    print("Meridian   urgency router   loss {:>14,.0f}".format(s1["loss"]))
    print("Northwind  umbra bids       loss {:>14,.0f}   {:.1f}% lower".format(
        s2["loss"], 100 * (s1["loss"] - s2["loss"]) / s1["loss"]))

    b3 = call("GET", "/v1/bids", key=k3)
    priced = [b for b in b3 if b["bid"] is not None]
    print("\nCortex signed up seconds ago and has sent zero signals.")
    print("Its bid table already has {} priced types, all borrowed:".format(len(priced)))
    for b in priced[:4]:
        print("   {:<16} {:>10,.0f}   {}".format(b["type"], b["bid"], b["source"]))

    print("\n" + "=" * 66)
    print("console   {}/".format(API))
    print("api docs  {}/docs".format(API))
    print("\nkeys")
    print("  Meridian   " + k1)
    print("  Northwind  " + k2)
    print("  Cortex     " + k3)
    with open("demo_keys.txt", "w") as f:
        f.write("Meridian Health   {}\nNorthwind Freight {}\nCortex Logistics  {}\n"
                .format(k1, k2, k3))
    print("\n(also written to demo_keys.txt)")


if __name__ == "__main__":
    main()
