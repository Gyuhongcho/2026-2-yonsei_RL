"""Passenger time model and route-score checks for the common experiment input."""
from collections import Counter, defaultdict, deque
from math import dist, inf, isfinite
from statistics import mean, median

import networkx as nx

from experiment_roads import boarding_key


HOURS = ("07", "08")


def point_node(node):
    return "walk:" + node


def vehicle_node(category, route, sequence):
    return f"{category}:{route}:{sequence}"


def bus_edges(bus, profiles, observations, unit, stop_connections, project, hour):
    observations_time, frequencies = observations
    rates = defaultdict(list)
    for (route, _, _, use_hour), rate in frequencies.items():
        if rate:
            rates[route, use_hour].append(rate)
    rate_by_route = {key: median(values) for key, values in rates.items()}
    counts = Counter()
    bridge = {}
    for route, (_, _, matches, _, admitted) in profiles.items():
        for a, b in zip(matches, matches[1:]):
            key = a.sequence, b.sequence, a.stop_id, b.stop_id
            if key in admitted:
                bridge[route, *key] = b.offset - a.offset
    edges = []
    for route, raw_stops in sorted(bus["route_stops"].items()):
        if (route, hour) not in rate_by_route:
            continue
        for sequence, stop_id in raw_stops:
            if stop_id in stop_connections:
                wait, source = boarding_key(route, sequence, stop_id, hour, frequencies, rate_by_route)
                edges.append([stop_id, vehicle_node("bus", route, sequence), wait, source])
        for (a, stop_a), (b, stop_b) in zip(raw_stops, raw_stops[1:]):
            if b != a + 1:
                continue
            start, end = vehicle_node("bus", route, a), vehicle_node("bus", route, b)
            value = observations_time.get((route, a, b, stop_a, stop_b, hour))
            if value and value > 0:
                cost, source = value / 60, "observed_source_seconds_inferred"
            elif (route, a, b, stop_a, stop_b) in bridge:
                cost = bridge[route, a, b, stop_a, stop_b] * .06 / unit["median_kmh_if_seconds"]
                cost, source = max(.2, cost), "modeled_from_topis_geometry"
            else:
                # A published consecutive passenger stop pair is enough to
                # model its ride time, but never creates a physical action.
                x, y = bus["stops"].get(stop_a), bus["stops"].get(stop_b)
                if not x or not y or None in x[1:3] or None in y[1:3]:
                    counts["no_observation_or_model_distance"] += 1
                    continue
                px, py = project.transform(x[1], x[2])
                qx, qy = project.transform(y[1], y[2])
                distance = ((px - qx) ** 2 + (py - qy) ** 2) ** .5
                cost = distance * 1.35 * .06 / unit["median_kmh_if_seconds"]
                cost, source = max(.2, cost), "modeled_chord_1_35"
            counts[source] += 1
            edges.append([start, end, round(cost, 5), source])
    return edges, dict(counts)


def normal_station(name):
    return name.split("(", 1)[0].strip().removesuffix("역")


def rail_edges(rail, timing, hubs, hour, params):
    lines = {"2", "5", "6"}
    rows = defaultdict(list)
    service = defaultdict(set)
    for line, stop, _, day, direction, train, start, end in timing["rail_schedule_20250930"]:
        if line in lines and day == "DAY" and end[:2] == hour and train:
            service[line, stop, direction].add(train)
    rate = defaultdict(list)
    for (line, _stop, _direction), trains in service.items():
        rate[line].append(len(trains))
    for row in timing["rail_standard_times_20240810"]:
        if row["호선"] in lines:
            rows[row["호선"]].append(row)
    tracks = []
    for line, sections in rows.items():
        for a, b in zip(sections, sections[1:]):
            if b["소요시간"] == "00:00" or not b["소요시간"]:
                continue
            start_name, end_name = (normal_station(row["역명"]) for row in (a, b))
            if start_name not in hubs or end_name not in hubs:
                continue
            minutes, seconds = (int(x) for x in b["소요시간"].split(":"))
            cost = minutes + seconds / 60
            start, end = (vehicle_node("rail", line, name) for name in (start_name, end_name))
            if start != end and cost > 0:
                tracks.extend([[start, end, cost, "2024_standard_rail_time"],
                               [end, start, cost, "2024_standard_rail_time"]])
    boards = []
    for _sid, name, line, _, _ in rail["stations"]:
        number = line.split("호", 1)[0]
        normalized = normal_station(name)
        if number in lines and normalized in hubs:
            wait = 30 / median(rate[number]) if rate[number] else params["fallback_rail_wait_min"]
            boards.append([normalized, vehicle_node("rail", number, normalized), wait])
    return tracks, boards


def weighted_edge(graph, a, b, minutes):
    present = graph.get_edge_data(a, b)
    if present is None or minutes < present["weight"]:
        graph.add_edge(a, b, weight=minutes)


def connect(graph, walk, ride, walk_m_per_min, wait):
    pedestrian = point_node(walk["node"])
    time = walk["connector_m"] / walk_m_per_min
    weighted_edge(graph, pedestrian, ride, time + wait)
    weighted_edge(graph, ride, pedestrian, time)


def passenger_graph(walk_edges, stop_connections, hubs, target_hubs, bus, rail, walk_speed):
    graph = nx.DiGraph()
    for a, b, meters in walk_edges:
        weighted_edge(graph, point_node(a), point_node(b), meters / walk_speed)
        weighted_edge(graph, point_node(b), point_node(a), meters / walk_speed)
    for a, b, cost, _source in bus:
        if a in stop_connections:
            connect(graph, stop_connections[a], b, walk_speed, cost)
        else:
            weighted_edge(graph, a, b, cost)
    tracks, boards = rail
    for a, b, time, _source in tracks:
        weighted_edge(graph, a, b, time)
    for hub, platform, wait in boards:
        for entrance in hubs[hub]:
            connect(graph, entrance["walk"], platform, walk_speed, wait)
    for hub in target_hubs:
        for entry in hubs[hub]:
            connection = entry["walk"]
            weighted_edge(graph, point_node(connection["node"]), "hub:target",
                          connection["connector_m"] / walk_speed)
    return graph


def add_service(graph, actions, stops, hour, params):
    for i, action in enumerate(actions):
        origin, destination = vehicle_node("new", "proposed", i), vehicle_node("new", "proposed", i + 1)
        stop = stops[action["from_stop_id"]]
        connect(graph, stop, origin, params["walk_m_per_min"], params["new_bus_headway_min"] / 2)
        weighted_edge(graph, origin, destination, action["times"][hour]["ride_min"] + (
            params["new_stop_dwell_min"] if i > 0 else 0))
    final = actions[-1]["to_stop_id"]
    # The final stop supports alighting only.
    walk = stops[final]
    weighted_edge(graph, destination, point_node(walk["node"]), walk["connector_m"] / params["walk_m_per_min"])


def times_to_hub(graph, points, params):
    reverse = nx.single_source_dijkstra_path_length(graph.reverse(copy=False), "hub:target")
    return {key: row["walk"]["connector_m"] / params["walk_m_per_min"]
                 + reverse.get(point_node(row["walk"]["node"]), inf) for key, row in points.items()}


def evaluate(graphs, site_od, grids, chosen, params):
    duration = {}
    access = {}
    factor = params["walk_m_per_min"]
    for hour, graph in graphs.items():
        for key, origin in site_od["origins"].items():
            from_walk = origin["walk"]
            by_node = nx.single_source_dijkstra_path_length(graph, point_node(from_walk["node"]))
            for code, dest in site_od["destinations"].items():
                to_walk = dest["walk"]
                total = (from_walk["connector_m"] + to_walk["connector_m"]) / factor
                duration[key, code, hour] = total + by_node.get(point_node(to_walk["node"]), inf)
        hub = times_to_hub(graph, {k: grids[k] for k in chosen}, params)
        access[hour] = mean(min(params["accessibility_time_cap_min"], value) for value in hub.values())
    return duration, access


def score(witness, baseline, project, grid_base, grid_project, params):
    improved = 0
    total = 0
    max_saving = 0.0
    for origin, destination, hour, flow in witness["od"]:
        key = origin, destination, hour
        a, b = baseline[key], project[key]
        if isfinite(a) and isfinite(b):
            max_saving = max(max_saving, a - b)
        if isfinite(b) and (not isfinite(a) or a - b + 1e-9 >= params["od_minimum_time_improvement_min"]):
            improved += flow
        total += flow
    s_od = 100 * improved / total
    base, proposed = mean(grid_base.values()), mean(grid_project.values())
    s_access = 100 * (base - proposed) / base
    return {"s_od": round(s_od, 6), "s_access": round(s_access, 6), "score": round((s_od + s_access) / 2, 6),
            "improved_trips": round(improved, 6), "total_trips": round(total, 6),
            "max_modeled_od_time_saving_min": round(max_saving, 6),
            "baseline_access_min": round(base, 6), "with_route_access_min": round(proposed, 6)}


def accepted_route_examples(actions, terminals, coverage, params, limit=8):
    """Find a few feasibility witnesses for data validation. No scoring or learning."""
    by_entry = defaultdict(list)
    for action in actions:
        by_entry[action["from_stop_id"], action["entry_link"]].append(action)
    start_keys, end_keys = set(), set()
    for stop, rows in terminals.items():
        for row in rows:
            key = stop, row["link_id"]
            if row["site_distance_m"] <= params["start_radius_m"]:
                start_keys.add(key)
            if "published_turnaround" in row["kinds"]:
                end_keys.add(key)
    queue = deque()
    for key in sorted(start_keys):
        for action in by_entry[key]:
            queue.append([action])
    accepted = []
    examined = 0
    required = set().union(*map(set, coverage.values()))
    if len(required) < 2:
        return accepted, examined
    while queue and examined < params["witness_search_max_paths"] and len(accepted) < limit:
        path = queue.popleft()
        examined += 1
        last = path[-1]
        ordered = [path[0]["from_stop_id"], *[p["to_stop_id"] for p in path]]
        if len(ordered) != len(set(ordered)):
            continue
        distance = sum(p["length_m"] for p in path)
        elapsed = {h: sum(p["times"][h]["ride_min"] for p in path)
                    + len(ordered) * params["new_stop_dwell_min"] for h in HOURS}
        if (distance > params["route_distance_limit_m"] or max(elapsed.values()) > params["route_time_limit_min"]
                or len(ordered) > params["route_stop_count_limit"]):
            continue
        covered = set().union(*(coverage[stop] for stop in ordered))
        end_key = last["to_stop_id"], last["exit_link"]
        if end_key in end_keys and covered == required:
            accepted.append({"action_ids": [p["id"] for p in path], "stop_ids": ordered,
                             "distance_m": round(distance, 2), "minutes_by_hour": elapsed})
        for option in by_entry[end_key]:
            if option["to_stop_id"] not in ordered and dist(
                    last["line_endpoints_metric"][-1], option["line_endpoints_metric"][0]) <= params["transition_max_gap_m"]:
                queue.append([*path, option])
    return accepted, examined
