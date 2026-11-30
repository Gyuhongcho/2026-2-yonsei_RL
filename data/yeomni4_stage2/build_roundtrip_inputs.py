"""Build four-period baseline inputs and evidence inventories for the round-trip study."""
import argparse
import csv
from collections import Counter, defaultdict
from datetime import datetime
import io
from math import ceil, isfinite
from pathlib import Path
from statistics import mean
from zipfile import ZipFile

import networkx as nx
from pyproj import Transformer
from shapely.geometry import shape

from build import load_bus_data, load_supplementary_timing, write_json
from build_experiment import make_coverage, read, sha256
from experiment_roads import build_actions, bus_observations, collapse_shared_actions, find_route_profiles, in_bounds
from experiment_roads import section_distance_km
from experiment_spatial import (demand_geography, make_snapper, model_hubs, project_area, resident_households,
                                residential_points, site_anchors, to_projected, walking_and_housing)
from experiment_times import bus_edges, passenger_graph, point_node, rail_edges, weighted_edge
from roundtrip_roads import screen_points, turnaround_evidence


PERIODS = {"morning_outbound": ("07", "08"), "evening_inbound": ("18", "19")}
HOURS = tuple(hour for hours in PERIODS.values() for hour in hours)
LIVING_DATES = ("20261026", "20261027", "20261028", "20261029", "20261030")
YEOMNI = "11440610"
NODE_CRS = "EPSG:5186"
SCHEMA = "yeomni4-roundtrip-input-v1"


def administrative_flows(files):
    totals = defaultdict(float)
    missing = set()
    dates = set()
    counts = Counter()
    for file in files:
        with ZipFile(file) as archive:
            member, = [item for item in archive.namelist() if item.lower().endswith(".csv")]
            with io.TextIOWrapper(archive.open(member), encoding="utf-8-sig") as stream:
                columns = next(csv.reader([next(stream)]))
                if columns[:2] != ["o_admdong_cd", "d_admdong_cd"]:
                    raise ValueError(f"Unexpected OD schema: {file.name}")
                reader = csv.DictReader((line for line in stream if YEOMNI in line[:24]), fieldnames=columns)
                previous = set()
                for row in reader:
                    date = row["etl_ymd"]
                    if date not in LIVING_DATES or datetime.strptime(date, "%Y%m%d").weekday() >= 5:
                        continue
                    dates.add(date)
                    clock = row["st_time_cd"].strip()
                    hour = clock.zfill(4)[:2] if len(clock) > 2 else clock.zfill(2)
                    origin, dest = row["o_admdong_cd"], row["d_admdong_cd"]
                    if hour in PERIODS["morning_outbound"] and origin == YEOMNI:
                        other = dest
                    elif hour in PERIODS["evening_inbound"] and dest == YEOMNI:
                        other = origin
                    else:
                        continue
                    key = date, hour, other
                    cell = tuple(row[column] for column in columns)
                    if cell in previous:
                        counts["exact_duplicate_rows"] += 1
                        continue
                    previous.add(cell)
                    value = row["cnt"].strip()
                    if value in {"", "*"}:
                        counts["suppressed_or_empty_rows"] += 1
                        missing.add(key)
                    else:
                        number = float(value)
                        if isfinite(number) and number >= 0:
                            totals[key] += number
                            counts[f"{hour}_numeric_rows"] += 1
                        else:
                            missing.add(key)
    by_pair = defaultdict(list)
    for (date, hour, place), value in sorted(totals.items()):
        if (date, hour, place) not in missing:
            by_pair[hour, place].append((date, value))
    flows = [{"hour": hour, "other_dong": place, "daily": daily,
              "weekday_average": mean(value for _, value in daily)}
             for (hour, place), daily in sorted(by_pair.items())]
    return flows, {"dates": sorted(dates), "rows": dict(counts), "missing_cells": sorted(missing)}


def project_demand(flows, site_points, zones, households, params):
    rows = []
    site_area = sum(p["area_m2"] for p in site_points.values())
    if not site_area or not households:
        raise ValueError("Households and project area must be positive")
    losses = Counter()
    for entry in flows:
        hour, code, observed = (entry[k] for k in ("hour", "other_dong", "weekday_average"))
        if code == YEOMNI:
            losses[hour, "within_dong_unallocated"] += observed
            continue
        zone = zones.get(code)
        if zone is None:
            losses[hour, "outside_area_or_unmapped_dong"] += observed
            continue
        fraction = zone["within_area_fraction"]
        losses[hour, "outside_area_fraction"] += observed * (1 - fraction)
        if not zone["walk"]:
            losses[hour, "unmapped_walking_connector"] += observed * fraction
            continue
        outbound = hour in PERIODS["morning_outbound"]
        for key, point in site_points.items():
            weight = observed / households * params["planned_households"] * fraction * point["area_m2"] / site_area
            if weight > 0:
                rows.append({"origin": f"site:{key}" if outbound else f"dong:{code}",
                             "destination": f"dong:{code}" if outbound else f"site:{key}",
                             "hour": hour, "observed_days": len(entry["daily"]),
                             "estimated_trips": {label: round(weight * v["occupancy"] * v["rate_factor"], 6)
                                                 for label, v in params["demand_scenarios"].items()}})
    return rows, [[*key, round(value, 6)] for key, value in sorted(losses.items())]


def baseline(hours, bus, profiles, obs, unit, stops, rail, supplement, walk, hubs, required_hubs,
             points, od, grids, project, params):
    speed = params["walk_m_per_min"]
    cap = params["accessibility_time_cap_min"]
    times, coverage, bus_networks, rail_networks, access = [], {}, {}, {}, {}
    for hour in hours:
        bus_networks[hour], stats = bus_edges(bus, profiles, obs, unit, stops, project, hour)
        rail_networks[hour] = rail_edges(rail, supplement, hubs, hour, params)
        coverage[hour] = {"bus_section_time_sources": dict(stats),
                          "rail_board_links": len(rail_networks[hour][1]),
                          "rail_lines_with_boarding": sorted({node.split(":")[1] for _, node, _ in rail_networks[hour][1]})}
        graph = passenger_graph(walk["edges"], stops, hubs, required_hubs,
                                bus_networks[hour], rail_networks[hour], speed)
        for entrances in required_hubs.values():
            for entry in entrances:
                connector = entry["walk"]
                weighted_edge(graph, "hub:source", point_node(connector["node"]), connector["connector_m"] / speed)
        access_graph = graph.reverse(copy=False) if hour in PERIODS["morning_outbound"] else graph
        target = "hub:target" if hour in PERIODS["morning_outbound"] else "hub:source"
        paths = nx.single_source_dijkstra_path_length(access_graph, target)
        access[hour] = {key: round(row["walk"]["connector_m"] / speed + paths[point_node(row["walk"]["node"])], 6)
                        for key, row in grids.items() if point_node(row["walk"]["node"]) in paths}
        by_origin = {}
        for pair in (p for p in od if p["hour"] == hour):
            start, end = (points[pair[key]]["walk"] for key in ("origin", "destination"))
            if start["node"] not in by_origin:
                by_origin[start["node"]] = nx.single_source_dijkstra_path_length(graph, point_node(start["node"]))
            path = by_origin[start["node"]].get(point_node(end["node"]))
            mins = round(path + (start["connector_m"] + end["connector_m"]) / speed, 6) if path is not None else None
            times.append([pair["origin"], pair["destination"], hour, mins,
                          "modeled" if mins is not None else "unconfirmed"])
    cohort = {}
    for period, period_hours in PERIODS.items():
        eligible = set.intersection(*(set(access[hour]) for hour in period_hours))
        ranked = sorted(eligible, key=lambda k: (-mean(min(cap, access[h][k]) for h in period_hours), k))
        chosen = ranked[:ceil(len(ranked) / 4)]
        cohort[period] = {"grid_ids": chosen, "unconfirmed_grid_count": len(grids) - len(eligible),
                          "baseline_mean_min": round(mean(min(cap, access[h][k])
                                                          for h in period_hours for k in chosen), 6) if chosen else None}
    return {"baseline_od_min": times, "baseline_hub_access_min": access, "low_access": cohort,
            "bus_edges": bus_networks, "rail_edges": rail_networks, "coverage": coverage}


def build(stage, raw, output):
    extra = raw / "experiment"
    params = read(stage / "experiment_parameters.json")
    bbox = read(stage / "settings.json")["search"]["bbox_wgs84"]
    project = Transformer.from_crs(4326, NODE_CRS, always_xy=True)
    inverse = Transformer.from_crs(NODE_CRS, 4326, always_xy=True)
    site_lonlat = shape(read(stage / "redevelopment_reference.geojson")["geometry"])
    site = to_projected(site_lonlat, project)
    area = project_area(bbox, project)
    walk, residential, entrances = walking_and_housing(raw, project, area, params["walk_boundary_buffer_m"])
    snap = make_snapper(walk["nodes"])
    anchors = site_anchors(site, snap, params)
    grids = residential_points(residential, site, snap, params)
    site_points, zones = demand_geography(extra, site, area, anchors, snap, project, params, include_unmapped=True)
    living = [raw / "living.zip" if date == "20261029" else extra / f"living_{date}.zip"
              for date in LIVING_DATES]
    flows, flow_audit = administrative_flows(living)
    if flow_audit["dates"] != list(LIVING_DATES):
        raise ValueError("Observed OD dates do not match the five configured weekdays")
    trips, losses = project_demand(flows, site_points, zones, resident_households(extra), params)
    points = ({f"site:{key}": row for key, row in site_points.items()} |
              {f"dong:{key}": row for key, row in zones.items()})

    bus = load_bus_data(raw, HOURS)
    rail = read(stage / "rail.json")
    supplement = load_supplementary_timing(raw, bus, rail, HOURS)
    evidence = read(extra / "topis_route_evidence.json")
    profiles, profile_issues = find_route_profiles(evidence, bus, project, params)
    obs = bus_observations(bus, supplement, HOURS)
    unit = section_distance_km(profiles, obs[0], HOURS)
    unit_by_hour = {hour: section_distance_km(profiles, obs[0], (hour,)) for hour in HOURS}
    actions, terminals, action_issues = build_actions(
        profiles, unit, obs, bbox, site_lonlat.representative_point().coords[0], project, params, HOURS)
    stop_coords = {key: row[1:3] for key, row in bus["stops"].items()
                   if None not in row[1:3] and in_bounds(row[1:3], bbox)}
    stops = {key: connection for key, xy in stop_coords.items()
             if (connection := snap(project.transform(*xy), params["stop_connector_max_m"]))}
    actions = collapse_shared_actions(
        [row for row in actions if row["from_stop_id"] in stops and row["to_stop_id"] in stops], HOURS)
    directional = sorted({(row[f"{end}_stop_id"], row[link]) for row in actions
                          for end, link in (("from", "entry_link"), ("to", "exit_link"))})
    candidate_ids = {stop for stop, _ in directional}
    coverage = make_coverage(walk, {key: stops[key] for key in candidate_ids}, anchors, params)
    hubs = model_hubs(rail, entrances, snap, project, params)
    required_hubs = {key: hubs[key] for key in read(stage / "settings.json")["search"]["hubs"]}
    baseline_inputs = baseline(HOURS, bus, profiles, obs, unit, stops, rail, supplement, walk,
                               hubs, required_hubs, points, trips, grids, project, params)
    admitted_turnarounds = []
    turnaround_audit = turnaround_evidence(profiles, bbox, terminals)
    source_osm = stage / "osm_candidate_network.json"
    points_audit = screen_points(read(source_osm), project, inverse, site, anchors, walk, snap, params)
    paths = [stage / name for name in ("settings.json", "experiment_parameters.json", "rail.json",
                                       "redevelopment_reference.geojson", "osm_candidate_network.json")]
    paths += [raw / name for name in ("travel.zip", "stops.xlsx", "routes.xlsx", "bus_run_counts.zip",
                                      "rail_schedule.csv", "rail_standard_section_times.csv")]
    paths += [extra / name for name in ("topis_route_evidence.json", "administrative_boundaries_20261001.geojson",
                                        "resident_households_202610.csv")]
    paths += living + sorted(raw.glob("osm_*.xml")) + sorted((raw / "probes").glob("rail_entrances*.csv"))
    network = {"metric_crs": NODE_CRS, "site_anchors": anchors, "actions": actions,
               "transition_rule": {"same_stop": True, "same_directed_link": True,
                                   "maximum_geometry_gap_m": params["transition_max_gap_m"]},
               "directional_existing_nodes": [
                   {"stop_id": stop, "link_id": link, "name": bus["stops"][stop][0], "wgs84": stop_coords[stop],
                    "walk": stops[stop], "anchors_covered": coverage[stop]} for stop, link in directional],
               "allowed_turns_in_observed_actions": [
                   list(pair) for pair in sorted({pair for row in actions for pair in zip(row["link_path"], row["link_path"][1:])})],
               "approved_new_stops": [], "approved_roundtrip_connections": admitted_turnarounds}
    audit = {"stop_locations": points_audit, "turnaround_candidates": turnaround_audit}
    demand = {"points": points, "administrative_cells": flows, "trip_estimates": trips,
              "losses_in_observed_mean_trips": losses, "source_audit": flow_audit}
    baseline_inputs.update({"walk": walk, "grid_points": grids, "hubs": hubs, "target_hubs": list(required_hubs),
                            "stop_connections": stops})
    verification = {"schema": SCHEMA, "phase": "pre_model_input_audit", "ready_for_model_design": False,
                    "periods": PERIODS, "source_hashes": {
                        (str(p.relative_to(raw)) if p.is_relative_to(raw) else str(p.name)).replace("\\", "/"):
                        sha256(p) for p in paths},
                    "counts": {"actions": len(actions), "existing_stop_ids": len(candidate_ids),
                               "directional_existing_nodes": len(directional), "screened_new_points": len(points_audit["points"]),
                               "screened_within_five_minutes": sum(p["within_five_min_in_screen"] for p in points_audit["points"]),
                               "admitted_new_points": 0, "turnaround_markers": len(turnaround_audit),
                               "turnaround_markers_with_observed_continuation": sum(
                                   row["observed_continuation"] is not None for row in turnaround_audit),
                               "admitted_roundtrip_connections": len(admitted_turnarounds), "od_rows": len(trips),
                               "modeled_od_times": sum(row[3] is not None for row in baseline_inputs["baseline_od_min"])},
                    "time_unit_check_by_hour": unit_by_hour,
                    "topis_profile_issues": dict(profile_issues), "action_issues": dict(action_issues),
                    "blocking_evidence": ["verified curb coordinates, legal stopping, and sidewalk connection",
                                          "verified arrival-to-opposite-departure paths and layover at both termini",
                                          "approved passability and turn evidence for roads outside TOPIS route evidence",
                                          "walking slope and preliminary geometry/operations assumptions for model inputs"],
                    "notes": ["Published bus time units inferred as seconds from speeds.",
                              "Rail running times and timetables are reference vintages, not 2026 observations.",
                              "Administrative living-movement demand includes all modes and is a household proxy.",
                              "No complete new route was generated or evaluated."]}
    if set(HOURS) != {row["hour"] for row in trips}:
        raise ValueError("Missing demand for at least one configured hour")
    if any(not cohort["grid_ids"] or not cohort["baseline_mean_min"] for cohort in baseline_inputs["low_access"].values()):
        raise ValueError("Missing accessibility denominator")
    output.mkdir(parents=True, exist_ok=True)
    for name, result in (("network", network), ("demand", demand), ("passenger_times", baseline_inputs),
                         ("evidence_audit", audit), ("verification", verification)):
        write_json(output / f"{name}.json", result)
    print(verification["counts"])


def main():
    stage = Path(__file__).parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=stage / "raw")
    parser.add_argument("--output", type=Path, default=stage / "roundtrip")
    args = parser.parse_args()
    build(stage, args.raw, args.output)


if __name__ == "__main__":
    main()
