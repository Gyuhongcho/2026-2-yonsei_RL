"""Construct a directed route search space from observed TOPIS service paths."""
from collections import Counter, defaultdict
from itertools import groupby
from dataclasses import dataclass
from math import hypot
from statistics import median

import numpy as np


@dataclass(frozen=True)
class StopMatch:
    sequence: int
    stop_id: str
    offset: float
    segment: int
    fraction: float
    error: float


def in_bounds(point, bbox):
    lon, lat = point
    return bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]


def match_stops(points, stop_rows, project, matching_limit):
    """Choose stop projections jointly so the assigned positions follow the route."""
    meters = np.array(project.transform(points[:, 0], points[:, 1])).T
    segments = np.diff(meters, axis=0)
    lengths = np.linalg.norm(segments, axis=1)
    cumulative = np.r_[0, np.cumsum(lengths)]
    square = np.maximum(lengths * lengths, 1e-12)
    layers = []
    for row in stop_rows:
        stop = np.array(project.transform(float(row["posX"]), float(row["posY"])))
        relative = stop - meters[:-1]
        fraction = np.clip(np.sum(relative * segments, axis=1) / square, 0, 1)
        errors = np.linalg.norm(relative - segments * fraction[:, None], axis=1)
        valid = np.flatnonzero((lengths > 0) & (errors <= matching_limit))
        matches = []
        for segment in valid:
            offset = cumulative[segment] + fraction[segment] * lengths[segment]
            match = StopMatch(int(row["stationOrd"]), str(row["stnId"]), float(offset),
                              int(segment), float(fraction[segment]), float(errors[segment]))
            if not layers:
                matches.append((match.error, match, None))
                continue
            choices = [(cost, i) for i, (cost, prev, _) in enumerate(layers[-1])
                       if prev.offset + 0.5 <= match.offset]
            if choices:
                cost, past = min(choices)
                matches.append((cost + match.error, match, past))
        if not matches:
            return None
        layers.append(matches)
    cursor = min(range(len(layers[-1])), key=lambda i: layers[-1][i][0])
    matched = []
    for layer in reversed(layers):
        _, stop, cursor = layer[cursor]
        matched.append(stop)
    return list(reversed(matched)), lengths


def geometry_slice(points, origin, dest):
    def projected(match):
        origin = points[match.segment]
        return origin + match.fraction * (points[match.segment + 1] - origin)

    positions = [projected(origin), *points[origin.segment + 1:dest.segment + 1], projected(dest)]
    return [[round(float(x), 7), round(float(y), 7)] for x, y in positions]


HOURS = ("07", "08")


def bus_observations(bus, supplementary, hours=HOURS):
    section_times = {}
    for route, seq, next_seq, src, dst, _, _, readings in bus["section_times"]:
        for hour in hours:
            times = [value for _, observed_hour, value in readings if observed_hour == hour]
            if times:
                section_times[route, int(seq), int(next_seq), src, dst, hour] = median(times)
    frequency = defaultdict(list)
    for _, hour, route, seq, node, count in supplementary["bus_counts"]:
        if count > 0:
            frequency[route, int(seq), node, hour].append(count)
    return section_times, {key: median(values) for key, values in frequency.items()}


def boarding_key(route, sequence, stop_id, hour, frequencies, route_hour_counts):
    rate = frequencies.get((route, sequence, stop_id, hour))
    if rate:
        return 30 / rate, "stop_sequence_hourly_run_count"
    if (route, hour) in route_hour_counts:
        return 30 / route_hour_counts[route, hour], "route_hour_median_run_count"
    return None, "no_positive_frequency_evidence"


def find_route_profiles(evidence, bus, project, parameters):
    route_shapes = {}
    exclusions = Counter()
    stops_by_route = bus["route_stops"]
    for route, source in sorted(evidence.items()):
        line, stops = source.get("line"), source.get("stops")
        if not line or not stops:
            exclusions["missing_route_line_or_stops"] += 1
            continue
        if any(str(row.get("routeId")) != route for row in [*line, *stops]):
            exclusions["response_route_id_mismatch"] += 1
            continue
        stops = sorted(stops, key=lambda row: int(row["stationOrd"]))
        now = [(int(row["stationOrd"]), str(row["stnId"])) for row in stops]
        if now != [tuple(pair) for pair in stops_by_route[route]]:
            exclusions["topis_and_november_stop_order_mismatch"] += 1
            # Reuse only local subsequences whose official stop identifiers and
            # order match both snapshots.
        points = np.array([(float(row["posX"]), float(row["posY"])) for row in line])
        if len(points) < 2 or not np.isfinite(points).all():
            exclusions["invalid_geometry"] += 1
            continue
        result = match_stops(points, stops, project, parameters["topis_stop_match_max_m"])
        if result is None:
            exclusions["route_stop_projections_not_ordered"] += 1
            continue
        matched, lengths = result
        historical_pairs = {(i, j, a, b) for (i, a), (j, b) in zip(stops_by_route[route], stops_by_route[route][1:])
                            if j == i + 1}
        route_shapes[route] = (source, points, matched, lengths, historical_pairs)
    return route_shapes, exclusions


def section_distance_km(route_shapes, raw_times, hours=HOURS):
    """Validate the proposed seconds interpretation against route distances."""
    implied_speeds = []
    for route, (_, _, matches, _, historical) in route_shapes.items():
        for a, b in zip(matches, matches[1:]):
            key = a.sequence, b.sequence, a.stop_id, b.stop_id
            distance = b.offset - a.offset
            if key not in historical or not 80 <= distance <= 1500:
                continue
            for hour in hours:
                observed = raw_times.get((route, *key, hour))
                if observed:
                    implied_speeds.append(3.6 * distance / observed)
    if not implied_speeds:
        raise ValueError("No overlap for checking bus-time units")
    center = median(implied_speeds)
    # The source provides numeric values but not a unit in its published schema.
    # Compare implied bus speeds under the two plausible units, seconds and minutes.
    if not 8 <= center <= 40:
        raise ValueError(f"Seconds interpretation not supported: median speed {center}")
    return {"seconds_inferred": True, "matched_section_hours": len(implied_speeds),
            "median_kmh_if_seconds": round(center, 3), "median_kmh_if_minutes": round(center / 60, 3)}


def build_actions(route_shapes, profiles, observations, bbox, site_point, project, params, hours=HOURS):
    raw_times, _ = observations
    actions, terminals = [], defaultdict(list)
    site_x, site_y = project.transform(*site_point)
    exclusions = Counter()
    for route, (source, points, matches, lengths, historical_edges) in sorted(route_shapes.items()):
        stops = {int(row["stationOrd"]): row for row in source["stops"]}
        turn_ids = {str(row.get("turnPlaceStationId")) for row in stops.values()}
        link_ids = [str(row.get("linkId") or "") for row in source["line"]]
        route_name = str(stops[matches[0].sequence].get("routNm") or route)
        match_by_seq = {m.sequence: m for m in matches}
        for stop in matches:
            row = stops[stop.sequence]
            lonlat = float(row["posX"]), float(row["posY"])
            link = link_ids[stop.segment]
            if not in_bounds(lonlat, bbox) or not link:
                continue
            kind = []
            if stop.sequence == matches[0].sequence:
                kind.append("published_route_start")
            if stop.stop_id in turn_ids and str(row.get("turnPlaceStationYn")).upper() == "Y":
                kind.append("published_turnaround")
            if kind:
                x, y = project.transform(*lonlat)
                terminals[stop.stop_id].append({"route_id": route, "sequence": stop.sequence, "kinds": kind,
                    "link_id": link, "site_distance_m": round(hypot(x - site_x, y - site_y), 2)})
        for i, a in enumerate(matches[:-1]):
            for j in range(i + 1, len(matches)):
                b = matches[j]
                distance = b.offset - a.offset
                if distance > params["stop_spacing_max_m"]:
                    break
                if distance < params["stop_spacing_min_m"]:
                    continue
                constituent = list(zip(matches[i:j], matches[i + 1:j + 1]))
                keys = [(c.sequence, d.sequence, c.stop_id, d.stop_id) for c, d in constituent]
                if any(key not in historical_edges for key in keys):
                    exclusions["no_same_order_in_november_snapshot"] += 1
                    continue
                if any(length > params["topis_max_vertex_gap_m"] for length in lengths[a.segment:b.segment + 1]):
                    exclusions["oversized_gap_in_source_shape"] += 1
                    continue
                line = geometry_slice(points, a, b)
                if not all(in_bounds(point, bbox) for point in line) or not all(
                    in_bounds((float(stops[m.sequence]["posX"]), float(stops[m.sequence]["posY"])), bbox)
                    for m in (a, b)
                ):
                    continue
                first_link, last_link = link_ids[a.segment], link_ids[b.segment]
                link_path = [link for link, _ in groupby(link_ids[a.segment:b.segment + 1])]
                if not all(link_path):
                    exclusions["missing_directed_link_id"] += 1
                    continue
                times = {}
                for hour in hours:
                    time_total, measured = 0, 0
                    for key in keys:
                        value = raw_times.get((route, *key, hour))
                        c, d = match_by_seq[key[0]], match_by_seq[key[1]]
                        if value:
                            time_total += value / 60
                            measured += 1
                        else:
                            time_total += (d.offset - c.offset) * .06 / profiles["median_kmh_if_seconds"]
                    times[hour] = {"ride_min": round(time_total, 5), "observed_legs": measured,
                                   "modeled_legs": len(keys) - measured}
                actions.append({"id": f"{route}:{a.sequence}-{b.sequence}", "route_id": route,
                    "route_name": route_name, "from_stop_id": a.stop_id, "to_stop_id": b.stop_id,
                    "from_sequence": a.sequence, "to_sequence": b.sequence, "entry_link": first_link,
                    "exit_link": last_link, "link_path": link_path, "length_m": round(distance, 4), "line_wgs84": line,
                    "line_endpoints_metric": [list(project.transform(*line[0])), list(project.transform(*line[-1]))],
                    "stop_match_error_m": [round(a.error, 2), round(b.error, 2)], "times": times})
    return actions, dict(terminals), exclusions


def collapse_shared_actions(actions, hours=HOURS):
    groups = defaultdict(list)
    for row in actions:
        groups[row["from_stop_id"], row["to_stop_id"], tuple(row["link_path"])].append(row)
    result = []
    for rows in groups.values():
        canonical = min(rows, key=lambda item: (sum(item["stop_match_error_m"]), item["id"]))
        output = dict(canonical)
        output["evidence_action_ids"] = [row["id"] for row in rows]
        output["times"] = {}
        for hour in hours:
            observations = [row["times"][hour] for row in rows]
            best = min(observations, key=lambda x: x["modeled_legs"] /
                       (x["observed_legs"] + x["modeled_legs"]))
            modeled_share = best["modeled_legs"] / (best["observed_legs"] + best["modeled_legs"])
            best_costs = [x["ride_min"] for x in observations if abs(
                x["modeled_legs"] / (x["observed_legs"] + x["modeled_legs"]) - modeled_share) < 1e-9]
            output["times"][hour] = {"ride_min": round(median(best_costs), 5),
                                     "matched_choice_count": len(best_costs), "modeled_leg_share": modeled_share}
        result.append(output)
    return sorted(result, key=lambda x: x["id"])
