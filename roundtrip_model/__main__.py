"""Run the Yeomni 4 common-budget comparison."""
import argparse
import json
from collections import defaultdict
from math import cos, hypot, radians
from pathlib import Path

from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

from .evaluation import PassengerData
from .roads import Roads
from .search import Environment, beam, monte_carlo


ROOT = Path(__file__).resolve().parent.parent
STAGE = ROOT / "data/yeomni4_stage2"


def load(name):
    return json.loads((STAGE / name).read_text(encoding="utf-8"))


def load_network(config):
    reference = load("roundtrip/network.json")
    proposed = load("roundtrip/evidence_audit.json")["stop_locations"]["points"]
    walk = load("roundtrip/passenger_times.json")["walk"]
    osm = load("osm_candidate_network.json")
    supplement_path = config.get("boundary_supplement")
    supplement = load(supplement_path) if supplement_path else {}
    for field in ("nodes_wgs84", "highway_ways", "mapped_restriction_relations"):
        osm[field].update(supplement.get(field, {}))
    boundary_edges = frozenset(supplement.get("boundary_edges", ()))
    roads = Roads(osm, walk, config, boundary_edges)
    if not boundary_edges <= roads.edges.keys():
        raise ValueError(f"Supplement links excluded by road rules: {sorted(boundary_edges - roads.edges.keys())}")
    anchors = reference["site_anchors"]
    nodes = {key: idx for idx, key in enumerate(walk["nodes"])}
    edges = [(nodes[a], nodes[b], meters) for a, b, meters in walk["edges"]]
    a, b, meters = zip(*edges)
    graph = csr_matrix((meters + meters, (a + b, b + a)), shape=(len(nodes), len(nodes)))
    walks = {
        name: (dijkstra(graph, indices=nodes[point["walk"]["node"]]), point["walk"]["connector_m"])
        for name, point in anchors.items()
    }

    def served_anchors(connection):
        node, meters = connection
        return [name for name, (dist, connector) in walks.items()
                if dist[nodes[node]] + connector + meters <= config["walk_mpm"] * config["service_walk_min"]]

    for row in proposed:
        xy = roads.metric(row["centerline_wgs84"])
        edge = row["id"].rsplit(":", 1)[0]
        if edge not in roads.edges:
            raise ValueError(f"Approved candidate missing from OSM roads: {edge}")
        covers = [name for name, mins in row["approximated_walk_min_from_centerline"].items()
                  if mins is not None and mins <= config["service_walk_min"]]
        roads.add_stop(row["id"], edge, xy, roads.walking(xy), covers, proposal=True)

    # Use the observed tangent only to identify the stop's boarding direction.
    # Search connectivity and subsequent turns come from OSM.
    directions = defaultdict(list)
    for action in reference["actions"]:
        xy = [roads.metric(point) for point in action["line_wgs84"]]
        for which, points in (("entry", xy), ("exit", xy[::-1])):
            stop = action["from_stop_id" if which == "entry" else "to_stop_id"]
            end = next((point for point in points[1:] if hypot(
                point[0] - points[0][0], point[1] - points[0][1]) >= 8), None)
            if end:
                sign = 1 if which == "entry" else -1
                direction = tuple(sign * (b - a) for a, b in zip(points[0], end))
                directions[stop, action[f"{which}_link"]].append(direction)
    manual_stops = supplement.get("stops", ())
    manual_ids = {row["stop_id"] for row in manual_stops}
    for row in reference["directional_existing_nodes"]:
        walk = row["walk"]
        if not walk or row["stop_id"] in manual_ids:
            continue
        xy = roads.metric(row["wgs84"])
        stop = row["stop_id"], row["link_id"]
        candidates = []
        for edge, (start, finish, _, length) in roads.edges.items():
            if edge in boundary_edges:
                continue
            _, gap = roads.offset(xy, edge)
            if gap > config["stop_match_m"]:
                continue
            dx, dy = (b - a for a, b in zip(roads.xy[start], roads.xy[finish]))
            cosines = [(dx * x + dy * y) / (length * hypot(x, y)) for x, y in directions[stop]]
            if cosines and max(cosines) >= .7:
                candidates.append((gap + 10 * (1 - max(cosines)), edge))
        if not candidates:
            continue
        _, edge = min(candidates)
        connection = walk["node"], walk["connector_m"]
        roads.add_stop(":".join(stop), edge, xy, connection, served_anchors(connection))
    for row in manual_stops:
        xy = roads.metric(row["wgs84"])
        edge = row["edge"]
        if roads.offset(xy, edge)[1] > config["stop_match_m"]:
            raise ValueError(f"Stop {row['ars_id']} is too far from supplemental link {edge}")
        connection = roads.walking(xy)
        roads.add_stop(f"{row['stop_id']}:{edge}", edge, xy, connection, served_anchors(connection))
    return Environment(roads, anchors, config)


def describe(state, roads):
    def path(item):
        return {"osm_edges": item.edges, "meters": item.meters, "minutes": item.minutes}

    return {
        "directions": [
            {"stops": [{"id": key, "wgs84": (
                            126.95 + roads.stops[key].xy[0] / (111_320 * cos(radians(37.55))),
                            37.55 + roads.stops[key].xy[1] / 111_000,
                        ), "proposal": roads.stops[key].proposal} for key in leg.stops],
             "paths": [path(item) for item in leg.paths], "minutes": leg.minutes}
            for leg in state.legs
        ],
        "turnarounds": [path(item) for item in state.turns],
    }


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.json"))
    parser.add_argument("--budget", type=positive, default=12)
    parser.add_argument("--episodes", type=positive, default=3000)
    parser.add_argument("--beam-widths", nargs="+", type=positive, default=[8, 16])
    parser.add_argument("--epsilons", nargs="+", type=float, default=[.15, .35])
    parser.add_argument("--seeds", nargs="+", type=int, default=[42, 43, 44])
    terminal = parser.add_mutually_exclusive_group()
    terminal.add_argument("--terminal-pair", nargs=4, metavar="STOP_ID",
                          help="Fix site departure, site arrival, outer arrival and outer departure for both methods")
    terminal.add_argument("--terminal-profile", type=Path,
                          help="JSON with the four directional IDs and operating evidence")
    parser.add_argument("--smoke-days", type=positive, help="Limit each split for diagnostics only")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if any(not 0 <= epsilon <= 1 for epsilon in args.epsilons):
        parser.error("epsilons must be between zero and one")
    config = json.loads(args.config.read_text(encoding="utf-8"))
    profile = None
    if args.terminal_profile:
        profile = json.loads(args.terminal_profile.read_text(encoding="utf-8"))
        if not isinstance(profile, dict):
            parser.error("terminal profile must be a JSON object")
        pair = profile.get("terminal_pair")
        if (profile.get("schema") != "yeomni4-fixed-terminal-pair-v1"
                or not isinstance(pair, list) or len(pair) != 4
                or any(not isinstance(stop, str) or not stop for stop in pair)):
            parser.error("terminal profile must contain four directional stop IDs")
        config["fixed_terminal_pair"] = pair
    elif args.terminal_pair is not None:
        config["fixed_terminal_pair"] = args.terminal_pair
    env = load_network(config)
    print(f"{len(env.roads.edges)} directed edges, {len(env.roads.stops)} stops, "
          f"{len(env.starts)} terminal pairs", flush=True)
    data = PassengerData(STAGE, load, env.roads, config, args.smoke_days)
    train = data.evaluator("train")
    validation = data.evaluator("validation")
    results = {"config": config, "smoke_days": args.smoke_days, "budget": args.budget,
               "method_results": {}, "dated_layers": {k: len(v) for k, v in data.fixed.items()}}
    if profile is not None:
        results["terminal_profile"] = profile
    winners = {}
    for method, options in (("beam", args.beam_widths), ("rl", args.epsilons)):
        runs = {}
        for option in options:
            runs[option] = []
            for seed in args.seeds:
                if method == "beam":
                    budget, stats = beam(env, train, args.budget, option, seed)
                else:
                    budget, stats = monte_carlo(env, train, args.budget, args.episodes, option, seed)
                state = budget.best[1] if budget.best else None
                row = {"seed": seed, **stats, "completed_evaluations": budget.used,
                       "unique_completed_routes": budget.unique_count,
                       "best_score_by_evaluation": budget.trace,
                       "train": budget.best[0] if state else None,
                       "validation": validation.score(state) if state else None}
                runs[option].append((row, state))
                print(f"{method} {option} seed {seed}: {budget.used} evaluations, "
                      f"train score {row['train']['score'] if state else 'no complete route'}", flush=True)

        def validation_rank(option):
            scores = [row["validation"]["score"] if state else -1 for row, state in runs[option]]
            return sum(scores) / len(scores)

        selected = max(options, key=validation_rank)
        winners[method] = runs[selected]
        results["method_results"][method] = {
            "selected_setting": selected,
            "selection": {option: [row for row, _ in values] for option, values in runs.items()},
            "feasible_run_rate": sum(state is not None for _, state in runs[selected]) / len(args.seeds),
        }
    test = data.evaluator("test")
    sensitivity = data.evaluator("test", include_anomaly=True) if data.anomaly else None
    for method, rows in winners.items():
        results["method_results"][method]["final"] = [
            {"seed": row["seed"], "test": test.score(state),
             "test_including_oct27_morning": sensitivity.score(state) if sensitivity else None,
             "route": describe(state, env.roads)}
            if state else {"seed": row["seed"], "test": None} for row, state in rows
        ]
    if args.output:
        args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                               encoding="utf-8")
    else:
        print(json.dumps(results, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
