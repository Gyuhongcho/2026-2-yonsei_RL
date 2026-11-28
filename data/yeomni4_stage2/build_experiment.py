"""Assemble and verify the common Stage 2 input; run no search comparison."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
from statistics import mean

import networkx as nx
from pyproj import Transformer
from shapely.geometry import shape

from build import write_json
from experiment_roads import (build_actions, bus_observations, collapse_shared_actions, find_route_profiles,
                              in_bounds, section_distance_km)
from experiment_spatial import (make_demand, make_snapper, model_hubs, project_area, residential_points,
                                site_anchors, to_projected, walking_and_housing)
from experiment_times import (HOURS, accepted_route_examples, add_service, bus_edges, evaluate,
                              passenger_graph, point_node, rail_edges, score, times_to_hub)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def make_coverage(walk, stops, anchors, params):
    speed = params["walk_m_per_min"]
    foot = nx.Graph()
    for a, b, meters in walk["edges"]:
        foot.add_edge(a, b, weight=meters / speed)
    coverage = defaultdict(set)
    for key, anchor in anchors.items():
        board = anchor["walk"]
        shortest = nx.single_source_dijkstra_path_length(foot, board["node"],
                              cutoff=params["service_maximum_walk_min"], weight="weight")
        for stop, stop_walk in stops.items():
            walking = shortest.get(stop_walk["node"], float("inf"))
            entrances = (board["connector_m"] + stop_walk["connector_m"]) / speed
            if entrances + walking <= params["service_maximum_walk_min"]:
                coverage[stop].add(key)
    return {key: sorted(coverage[key]) for key in stops}


def build(params, stage, raw, output):
    extra = raw / "experiment"
    bus, rail, supplement, local_demand, site_ref, old_settings = [
        read(stage / name) for name in ("bus.json", "rail.json", "supplementary_timing.json",
             "demand.json", "redevelopment_reference.geojson", "settings.json")]
    bbox = old_settings["search"]["bbox_wgs84"]
    projector = Transformer.from_crs(4326, 5186, always_xy=True)
    site_lonlat = shape(site_ref["geometry"])
    site = to_projected(site_lonlat, projector)
    area = project_area(bbox, projector)
    walk, residential, entrances = walking_and_housing(raw, projector, area, params["walk_boundary_buffer_m"])
    snap = make_snapper(walk["nodes"])
    anchors = site_anchors(site, snap, params)
    grids = residential_points(residential, site, snap, params)
    demand = make_demand(extra, local_demand, site, area, anchors, snap, projector, params)
    hubs = model_hubs(rail, entrances, snap, projector, params)
    assert set(hubs) >= set(old_settings["search"]["hubs"]), "At least one designated hub is unmapped"
    required_hubs = {key: hubs[key] for key in old_settings["search"]["hubs"]}

    evidence = read(extra / "topis_route_evidence.json")
    profiles, bad_profiles = find_route_profiles(evidence, bus, projector, params)
    obs = bus_observations(bus, supplement)
    unit = section_distance_km(profiles, obs[0])
    actions, terminals, bad_sections = build_actions(
        profiles, unit, obs, bbox, site_lonlat.representative_point().coords[0], projector, params)
    stop_coords = {key: tuple(row[1:3]) for key, row in bus["stops"].items()
                  if None not in row[1:3] and in_bounds(tuple(row[1:3]), bbox)}
    stop_connections = {key: m for key, point in stop_coords.items()
                        if (m := snap(projector.transform(*point), params["stop_connector_max_m"]))}
    actions = [a for a in actions if {a["from_stop_id"], a["to_stop_id"]} <= stop_connections.keys()]
    evidence_count = len(actions)
    road_routes = len({a["route_id"] for a in actions})
    actions = collapse_shared_actions(actions)
    valid_stops = {a["from_stop_id"] for a in actions} | {a["to_stop_id"] for a in actions}
    candidate_stops = {k: stop_connections[k] for k in sorted(valid_stops)}
    terminals = {k: rows for k, rows in terminals.items() if k in candidate_stops}
    coverage = make_coverage(walk, candidate_stops, anchors, params)
    assert set().union(*map(set, coverage.values())) == set(anchors), "Planned access points are not both served"
    feasible, examined = accepted_route_examples(actions, terminals, coverage, params, limit=5000)
    unique = {}
    for witness in feasible:
        unique.setdefault(tuple(witness["stop_ids"]), witness)
    signatures = sorted(unique, key=lambda stops: (stops[0], stops[-1], len(stops), stops))
    if len(signatures) > 36:
        signatures = [signatures[round(i * (len(signatures) - 1) / 35)] for i in range(36)]
    witnesses = [unique[key] for key in signatures]
    if not witnesses:
        raise ValueError(f"No feasible diagnostic route in {examined} examined paths. Review joins and parameters.")

    bus_time_coverage = {}
    bus_links = {}
    rail_links = {}
    originals = {}
    for hour in HOURS:
        bus_links[hour], bus_time_coverage[hour] = bus_edges(
            bus, profiles, obs, unit, stop_connections, projector, hour)
        rail_links[hour] = rail_edges(rail, supplement, hubs, hour, params)
        originals[hour] = passenger_graph(walk["edges"], stop_connections, hubs, required_hubs,
                                         bus_links[hour], rail_links[hour], params["walk_m_per_min"])
    baseline_grid = {hour: times_to_hub(graph, grids, params) for hour, graph in originals.items()}
    ranked = sorted(grids, key=lambda key: (-mean(baseline_grid[h][key] for h in HOURS), key))
    selected = ranked[:max(1, (len(ranked) + 3) // 4)]
    t0, a0 = evaluate(originals, demand, grids, selected, params)
    assert t0 and all(0 < time < float("inf") for time in t0.values())
    assert 0 < mean(a0.values()), "Access denominator is zero"
    action_index = {action["id"]: action for action in actions}
    near_site_stops = {stop for stop, linked in coverage.items() if linked}
    observed_stop_od = Counter()
    for _, hour, source, destination, passengers in local_demand["local_bus_to_bus_od"]:
        if hour in HOURS and source in near_site_stops:
            observed_stop_od[destination] += passengers
    for witness in witnesses:
        graphs = {hour: graph.copy() for hour, graph in originals.items()}
        route = [action_index[key] for key in witness["action_ids"]]
        for hour, graph in graphs.items():
            add_service(graph, route, candidate_stops, hour, params)
        t1, a1 = evaluate(graphs, demand, grids, selected, params)
        assert all(0 < value <= t0[key] + 1e-9 for key, value in t1.items())
        witness["by_scenario"] = {
            key: score(row, t0, t1, a0, a1, params) for key, row in demand["scenarios"].items()
        }
    stats = {
        "topis_received_route_count": len(evidence), "matched_routes": len(profiles),
        "profile_notices": dict(bad_profiles), "excluded_action_checks": dict(bad_sections),
        "input_vertices_walk": len(walk["nodes"]), "walk_segments": len(walk["edges"]),
        "walking_nodes_outside_main_component": walk["discarded_disconnected_nodes"],
        "candidate_actions": len(actions), "raw_action_evidence_count": evidence_count,
        "candidate_stops": len(candidate_stops),
        "terminal_stops_with_direction_evidence": len(terminals),
        "road_candidate_route_count": road_routes,
        "near_site_stop_od_check": {
            "origin_candidate_stops": len(near_site_stops),
            "historical_passengers_over_baseline_week": sum(observed_stop_od.values()),
            "most_used_destination_stops": [[stop, bus["stops"][stop][0], count]
                                           for stop, count in observed_stop_od.most_common(5)],
        },
        "modeled_bus_timing_coverage": bus_time_coverage, "time_source_unit_check": unit,
        "site_anchor_stop_counts": {anchor: sum(anchor in v for v in coverage.values()) for anchor in anchors},
        "demand_scenarios": {key: {k: v for k, v in row.items() if k != "od"}
                             for key, row in demand["scenarios"].items()},
        "grid_origins": len(demand["origins"]), "destination_zones": len(demand["destinations"]),
        "forecast_pairs_baseline_evaluated": len(t0),
        "residential_grids": len(grids), "low_access_grids": len(selected),
        "designated_hub_entrances": {key: len(value) for key, value in required_hubs.items()},
        "feasibility_witnesses": len(witnesses), "paths_examined_for_feasibility": examined,
        "distinct_feasible_stop_lists_seen": len(unique),
    }
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / "network.json", {"actions": actions, "terminals": terminals,
                    "stops": {key: {"name": bus["stops"][key][0], "walk": candidate_stops[key],
                                   "wgs84": stop_coords[key], "anchors_covered": coverage[key]} for key in candidate_stops},
                    "transition_rule": "same stop_id, same directed TOPIS entry/exit link, and geometry endpoints no more than configured transition gap apart",
                    "access_anchors": anchors})
    write_json(output / "demand.json", demand)
    write_json(output / "passenger_times.json", {"walk": walk, "stop_connections": stop_connections,
                    "bus_edges": bus_links, "rail_edges": rail_links, "entrances": hubs,
                    "target_hubs": list(required_hubs), "grid_points": grids, "low_access_keys": selected,
                    "baseline_od_min": [[*key, round(value, 6)] for key, value in sorted(t0.items())],
                    "baseline_access_mean_min": a0, "metric_crs": "EPSG:5186"})
    write_json(output / "verification.json", {"coverage": stats, "route_witnesses": witnesses,
                    "source_hashes": {file: sha256(extra / file) for file in (
                    "topis_route_evidence.json", "resident_households_202610.csv", "administrative_boundaries_20261001.geojson")}})
    print(json.dumps(stats, indent=2, ensure_ascii=False))
    print("Witness scores:", [r["by_scenario"]["base"]["score"] for r in witnesses])


def main():
    parser = argparse.ArgumentParser()
    stage = Path(__file__).parent
    parser.add_argument("--raw", type=Path, default=stage / "raw")
    parser.add_argument("--output", type=Path, default=stage / "experiment")
    args = parser.parse_args()
    build(read(stage / "experiment_parameters.json"), stage, args.raw, args.output)


if __name__ == "__main__":
    main()
