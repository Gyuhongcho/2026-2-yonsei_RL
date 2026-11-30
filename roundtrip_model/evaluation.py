"""Date-matched passenger networks and the common OD/accessibility objective."""
import csv
import gzip
from collections import defaultdict
from functools import lru_cache
from math import ceil
from statistics import mean, median

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra


SPLITS = ("train", "validation", "test")
MORNING = ("07", "08")


def rows(path):
    with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
        yield from csv.DictReader(stream)


class PassengerData:
    def __init__(self, stage, loads, roads, config, days):
        self.stage, self.config, self.roads = stage, config, roads
        self.geography = loads("roundtrip/demand.json")["points"]
        self.households = loads("experiment/demand.json")["resident_households_202610"]
        self.reference = loads("roundtrip/passenger_times.json")
        self.bus = loads("bus.json")
        self.fixed = {}
        for split in SPLITS:
            groups = defaultdict(list)
            for row in rows(stage / "temporal" / f"od_{split}.csv.gz"):
                groups[row["day"], row["departure_hour"]].append(row)
            selected = sorted({day for day, _ in groups})[:days]
            self.fixed[split] = {key: values for key, values in groups.items() if key[0] in selected}
        selected_keys = set().union(*(data.keys() for data in self.fixed.values()))
        self.anomaly = defaultdict(list)
        test_days = {day for day, _ in self.fixed["test"]}
        for row in rows(stage / "temporal/od_test_clipped_anomaly.csv.gz"):
            if row["day"] in test_days:
                self.anomaly[row["day"], row["departure_hour"]].append(row)
        selected_keys.update(self.anomaly)
        self.times, self.runs = defaultdict(dict), defaultdict(dict)
        for row in rows(stage / "temporal/evaluation_bus_section_times.csv.gz"):
            key = row["day"], row["hour"]
            if key in selected_keys:
                section = tuple(row[k] for k in ("route_id", "from_order", "to_order", "from_stop", "to_stop"))
                self.times[key][section] = float(row["published_time"]) / 60
        for row in rows(stage / "temporal/evaluation_bus_run_counts.csv.gz"):
            key = row["day"], row["hour"]
            if key in selected_keys:
                self.runs[key][row["route_id"], str(row["stop_order"]), row["stop_id"]] = int(row["positive_count"])
        self.node = {}
        self.common = {}
        self.grid = self.reference["grid_points"]
        for a, b, meters in self.reference["walk"]["edges"]:
            self.edge(self.common, f"walk:{a}", f"walk:{b}", meters / config["walk_mpm"])
            self.edge(self.common, f"walk:{b}", f"walk:{a}", meters / config["walk_mpm"])
        for name in self.reference["target_hubs"]:
            for entry in self.reference["hubs"][name]:
                walk, minutes = self.walk(entry["walk"])
                self.edge(self.common, walk, "hub:arrive", minutes)
                self.edge(self.common, "hub:depart", walk, minutes)

    def edge(self, edges, a, b, minutes):
        key = self.node.setdefault(a, len(self.node)), self.node.setdefault(b, len(self.node))
        edges[key] = min(edges.get(key, float("inf")), max(1e-8, minutes))

    def walk(self, point):
        return f'walk:{point["node"]}', point["connector_m"] / self.config["walk_mpm"]

    def connect(self, edges, walk, vehicle, wait):
        key, minutes = self.walk(walk)
        self.edge(edges, key, vehicle, minutes + wait)
        self.edge(edges, vehicle, key, minutes)

    def bus_graph(self, edges, key):
        rates = defaultdict(list)
        for (route, _, _), count in self.runs[key].items():
            rates[route].append(count)
        stops = self.reference["stop_connections"]
        for route, sequence in self.bus["route_stops"].items():
            if route not in rates:
                continue
            fallback_rate = median(rates[route])
            for order, stop in sequence:
                if stop in stops:
                    rate = self.runs[key].get((route, str(order), stop), fallback_rate)
                    self.connect(edges, stops[stop], f"bus:{route}:{order}", 30 / rate)
            for (a, start), (b, finish) in zip(sequence, sequence[1:]):
                if b != a + 1:
                    continue
                value = self.times[key].get((route, str(a), str(b), start, finish))
                if value is None:
                    x, y = self.bus["stops"].get(start), self.bus["stops"].get(finish)
                    if not x or not y or None in (*x[1:3], *y[1:3]):
                        continue
                    x, y = self.roads.metric(x[1:3]), self.roads.metric(y[1:3])
                    value = max(.2, np.hypot(x[0] - y[0], x[1] - y[1]) * 1.35 * .06
                                / self.config["baseline_bus_fallback_kmh"])
                self.edge(edges, f"bus:{route}:{a}", f"bus:{route}:{b}", value)

    def demand(self, observations, hour):
        origin_points = {key: value for key, value in self.geography.items() if key.startswith("site:")}
        area = sum(point["area_m2"] for point in origin_points.values())
        config = self.config
        for row in observations:
            code = "dong:" + row["other_administrative_dong"]
            destination = self.geography.get(code)
            if not destination or not destination["walk"]:
                continue
            demand = float(row["published_estimated_movements"]) * config["households"] / self.households
            demand *= config["occupancy"] * config["trip_rate_factor"] * destination["within_area_fraction"]
            for key, point in origin_points.items():
                pair = (key, code) if hour in MORNING else (code, key)
                yield (*pair, demand * point["area_m2"] / area)

    def matrix(self, edges, size):
        a, b = zip(*edges)
        return csr_matrix((list(edges.values()), (a, b)), shape=(size, size))

    def evaluator(self, split, include_anomaly=False):
        # Build indices once before creating any sparse graph.
        days = []
        observations_by_day = self.fixed[split]
        if include_anomaly:
            if split != "test":
                raise ValueError("Anomaly sensitivity is available only for held-out data")
            observations_by_day = {**observations_by_day, **self.anomaly}
        for key, observations in sorted(observations_by_day.items()):
            hour = key[1]
            edges = self.common.copy()
            self.bus_graph(edges, key)
            tracks, boards = self.reference["rail_edges"][hour]
            for a, b, minutes, _ in tracks:
                self.edge(edges, a, b, minutes)
            for hub, vehicle, wait in boards:
                for entry in self.reference["hubs"][hub]:
                    self.connect(edges, entry["walk"], vehicle, wait)
            days.append((key, edges, tuple(self.demand(observations, hour))))
        size = len(self.node) + 2 * self.config["stop_limit"]
        return Evaluator(self, days, size)


class Evaluator:
    def __init__(self, data, days, size):
        self.data, self.size = data, size
        self.layers = []
        self.grids = [data.walk(point["walk"]) for point in data.grid.values()]
        self.grid_nodes = [data.node[key] for key, _ in self.grids]
        self.grid_connectors = np.array([cost for _, cost in self.grids])
        self.points = {key: data.walk(point["walk"]) for key, point in data.geography.items() if point["walk"]}
        self.node_count = size - 2 * data.config["stop_limit"]
        for key, edges, demand in days:
            a, b, weights = zip(*demand)
            sources = sorted({self.node(a1) for a1 in a})
            source_index = {node: i for i, node in enumerate(sources)}
            od_indices = ([source_index[self.node(x)] for x in a], [self.node(y) for y in b])
            connectors = np.array([self.points[x][1] + self.points[y][1] for x, y in zip(a, b)])
            layer = (key, data.matrix(edges, size), sources, od_indices, connectors, np.array(weights))
            self.layers.append((*layer, *self.times(layer, layer[1])))
        self.low = {}
        self.partial_layers = None
        for morning in (True, False):
            access = np.mean([layer[-1] for layer in self.layers if (layer[0][1] in MORNING) == morning], axis=0)
            self.low[morning] = sorted(range(len(access)), key=lambda idx: (-access[idx], list(data.grid)[idx]))[
                :ceil(len(access) / 4)]

    def node(self, point):
        return self.data.node[self.points[point][0]]

    def times(self, layer, matrix):
        key, _, sources, od_indices, connectors, _ = layer
        morning = key[1] in MORNING
        hub = self.data.node["hub:arrive" if morning else "hub:depart"]
        dist = dijkstra(matrix, indices=sources)
        access = dijkstra(matrix.T.tocsr() if morning else matrix, indices=hub)[self.grid_nodes]
        return dist[od_indices] + connectors, np.minimum(
            self.data.config["access_cap_min"], access + self.grid_connectors)

    def overlay(self, legs):
        matrix_edges = {}
        config = self.data.config
        for direction, leg in enumerate(legs):
            if len(leg.stops) < 2:
                continue
            for i, key in enumerate(leg.stops):
                stop = self.data.roads.stops[key]
                walk = self.data.node[f"walk:{stop.walk[0]}"]
                vehicle = self.node_count + direction * config["stop_limit"] + i
                minutes = stop.walk[1] / config["walk_mpm"]
                if i < len(leg.paths):
                    matrix_edges[walk, vehicle] = minutes + config["headway_min"] / 2
                    matrix_edges[vehicle, vehicle + 1] = leg.paths[i].minutes + (config["dwell_min"] if i else 0)
                matrix_edges[vehicle, walk] = max(1e-8, minutes)
        return self.data.matrix(matrix_edges, self.size) if matrix_edges else None

    @lru_cache(maxsize=2048)
    def measurements(self, legs):
        overlay = self.overlay(legs)
        result = {True: defaultdict(float), False: defaultdict(float)}
        for *layer, baseline_od, baseline_access in self.layers:
            if overlay is None:
                proposed_od, proposed_access = baseline_od, baseline_access
            else:
                proposed_od, proposed_access = self.times(layer, layer[1] + overlay)
            morning = layer[0][1] in MORNING
            bin_ = result[morning]
            weights = layer[-1]
            available = np.isfinite(baseline_od) & np.isfinite(proposed_od)
            saving = baseline_od[available] - proposed_od[available]
            improved = np.isinf(baseline_od) & np.isfinite(proposed_od)
            improved[available] = saving >= self.data.config["od_threshold_min"] - 1e-9
            bin_["improved_trips"] += float(weights[improved].sum())
            bin_["trips"] += float(weights.sum())
            bin_["minutes_saved"] += float(weights[available] @ saving)
            low = self.low[morning]
            bin_["access_base"] += float(baseline_access[low].mean())
            bin_["access_new"] += float(proposed_access[low].mean())
        return result

    def score(self, state):
        values = {key: dict(value) for key, value in self.measurements(state.legs).items()}
        for out in values.values():
            out["od_score"] = 100 * out["improved_trips"] / out["trips"]
            out["access_score"] = 100 * (out["access_base"] - out["access_new"]) / out["access_base"]
        od = 100 * sum(v["improved_trips"] for v in values.values()) / sum(v["trips"] for v in values.values())
        access = mean(v["access_score"] for v in values.values())
        return {"score": (od + access) / 2, "od_score": od, "access_score": access,
                "morning": dict(values[True]), "evening": dict(values[False])}

    def prepare_partial_layers(self):
        self.partial_nodes = {stop.id: self.data.node[f"walk:{stop.walk[0]}"]
                              for stop in self.data.roads.stops.values()}
        walk_nodes = sorted(set(self.partial_nodes.values()))
        self.walk_position = {node: i for i, node in enumerate(walk_nodes)}
        self.partial_layers = []
        first_day = self.layers[0][0][0]
        for key, matrix, sources, (origin_idx, target_nodes), connectors, weights, baseline_od, baseline_access in self.layers:
            if key[0] != first_day:
                continue
            morning = key[1] in MORNING
            hub = self.data.node["hub:arrive" if morning else "hub:depart"]
            grids = [self.grid_nodes[i] for i in self.low[morning]]
            queries_from = [sources[i] for i in origin_idx] + (grids if morning else [hub] * len(grids))
            queries_to = list(target_nodes) + ([hub] * len(grids) if morning else grids)
            sources = sorted(set(queries_from))
            positions = {node: i for i, node in enumerate(sources)}
            forward = dijkstra(matrix, indices=sources)
            from_stop = dijkstra(matrix, indices=walk_nodes)
            self.partial_layers.append((
                forward[np.ix_([positions[node] for node in queries_from], walk_nodes)],
                from_stop[:, queries_to], from_stop[:, walk_nodes],
                baseline_od, baseline_access[self.low[morning]], connectors,
                self.grid_connectors[self.low[morning]], weights,
            ))

    @lru_cache(maxsize=4096)
    def partial_legs(self, legs):
        if not any(leg.paths for leg in legs):
            return 0.
        if self.partial_layers is None:
            self.prepare_partial_layers()
        stops = list(dict.fromkeys(stop for leg in legs for stop in leg.stops))
        positions = {stop: i for i, stop in enumerate(stops)}
        nodes = [self.walk_position[self.partial_nodes[stop]] for stop in stops]
        config = self.data.config
        boarding = np.full((len(stops), len(stops)), np.inf)
        for leg in legs:
            for i, origin in enumerate(leg.stops[:-1]):
                time = config["headway_min"] / 2 + self.data.roads.stops[origin].walk[1] / config["walk_mpm"]
                for j, path in enumerate(leg.paths[i:], i + 1):
                    time += path.minutes + (config["dwell_min"] if j > i + 1 else 0)
                    dest = leg.stops[j]
                    a, b = positions[origin], positions[dest]
                    boarding[a, b] = min(boarding[a, b], time + self.data.roads.stops[dest].walk[1] / config["walk_mpm"])
        trip_save = total = 0.
        access = []
        for origins, destinations, baseline, od, access_base, od_connect, grid_connect, weights in self.partial_layers:
            distances = np.minimum(baseline[np.ix_(nodes, nodes)], boarding)
            for i in range(len(nodes)):
                distances = np.minimum(distances, distances[:, i, None] + distances[None, i, :])
            entry = np.min(origins[:, nodes, None] + distances[None, :, :], axis=1)
            proposed = np.min(entry + destinations[nodes, :].T, axis=1)
            proposed_od = proposed[:len(od)] + od_connect
            access_new = np.minimum(access_base, proposed[len(od):] + grid_connect)
            usable = np.isfinite(od) & np.isfinite(proposed_od)
            trip_save += float(weights[usable] @ np.maximum(0., od[usable] - proposed_od[usable]))
            total += float(weights.sum())
            access.append(1 - float(access_new.mean() / access_base.mean()))
        return .5 * min(1., trip_save / total / config["od_threshold_min"]) + .5 * mean(access)

    def partial(self, state):
        return self.partial_legs(state.legs)
