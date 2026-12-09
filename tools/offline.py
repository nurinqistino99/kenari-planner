"""Run planners directly against the simulator code (no HTTP) for fast experiments.
Only for testing: the real system talks to the simulator over HTTP (run.py)."""
import json
import os
import sys


def load_sim(sim_dir):
    """Import the simulator from factory-sim/app and build the same dict that GET /master returns."""
    sys.path.insert(0, os.path.join(sim_dir, "app"))
    import master as M
    from sim import Sim
    master = dict(
        stations={k: dict(name=v[0], capacity_min_per_day=v[1], setup_min=v[2]) for k, v in M.STATIONS.items()},
        overtime=dict(max_min_per_station_per_day=M.OT_MAX_MIN, cost_per_min=M.OT_COST_PER_MIN),
        products={k: dict(name=v[0], routing_min_per_unit=v[1], bom=[dict(material=m, qty=q, station=s) for m, q, s in v[2]])
                  for k, v in M.PRODUCTS.items()},
        materials={k: dict(name=v[0], unit_cost=v[1], supplier_options=[dict(supplier=o[0], lead_days=o[1], moq=o[2], order_multiple=o[3], price_factor=o[4])
                                                                          for o in v[2]]) for k, v in M.MATERIALS.items()},
        suppliers=M.SUPPLIERS, expedite=dict(lead_days=M.EXPEDITE_LEAD, price_factor=M.EXPEDITE_PREMIUM),
        costs=dict(holding_rate_per_day=M.HOLD_RATE))
    return Sim, master


def run(Sim, master, scenario, make_plan):
    """Play a whole scenario (a path or a dict). Returns the finished Sim object."""
    s = Sim(scenario)
    while True:
        b = json.loads(json.dumps(s.briefing()))   # same shape as the HTTP briefing
        if b["finished"]:
            break
        s.submit(make_plan(b, master))
    return s