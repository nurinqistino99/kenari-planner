"""Make perturbed copies of a scenario so planner changes are judged on many runs, not one.
Order quantities change by up to +/-20% and due dates by -1..+1 day; events are kept."""
import copy, json, random


def make_variants(path, n, seed=0):
    base = json.load(open(path))
    out = []
    for k in range(n):
        rnd = random.Random(seed * 1000 + k)
        sc = copy.deepcopy(base)
        sc["name"] = f"{base['name']}-v{k}"
        orders = list(sc["orders"]) + [e["order"] for e in sc["events"] if e["type"] == "new_order"]
        for o in orders:
            o["qty"] = max(20, int(round(o["qty"] * rnd.uniform(0.8, 1.2) / 10) * 10))
            o["due"] = max(o.get("received_day", 0) + 2, o["due"] + rnd.randint(-1, 1))
        out.append(sc)
    return out