"""Directed OSM road routing with turn state preserved at every stop."""
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from heapq import heappop, heappush
from itertools import count
from math import cos, hypot, radians

import numpy as np
from scipy.spatial import cKDTree


@dataclass(frozen=True)
class Stop:
    id: str
    edge: str
    offset: float
    xy: tuple
    walk: tuple
    covers: frozenset
    proposal: bool


@dataclass(frozen=True)
class Path:
    edges: tuple
    meters: float
    minutes: float
    arrival: tuple


class Roads:
    def __init__(self, osm, walk, config, boundary_edges=()):
        self.config = config
        self.nodes_wgs84 = osm["nodes_wgs84"]
        self.xy = {key: self.metric(xy) for key, xy in self.nodes_wgs84.items()}
        # Calibrate coordinates against the published EPSG:5186 walking nodes.
        shared = sorted(self.xy.keys() & walk["nodes"].keys())
        self.transform = np.linalg.lstsq(
            [(*self.xy[key], 1) for key in shared],
            [walk["nodes"][key] for key in shared], rcond=None,
        )[0]
        self.walk_ids = list(walk["nodes"])
        self.walk_index = cKDTree([walk["nodes"][key] for key in self.walk_ids])
        self.edges, self.after = {}, defaultdict(list)
        self.node_rules, self.way_rules = defaultdict(list), defaultdict(list)
        self.way_nodes = {key: set(row["nodes"]) for key, row in osm["highway_ways"].items()}
        west, south, east, north = config["bbox"]
        for way, row in osm["highway_ways"].items():
            tags = row["tags"]
            kind = tags.get("highway")
            if kind not in config["road_classes"] or not self.admitted(tags):
                continue
            one = tags.get("oneway", "yes" if tags.get("junction") == "roundabout" else "no")
            for index, (a, b) in enumerate(zip(row["nodes"], row["nodes"][1:])):
                if a not in self.xy or b not in self.xy or a == b:
                    continue
                inside = all(west <= x <= east and south <= y <= north for x, y in
                             (self.nodes_wgs84[a], self.nodes_wgs84[b]))
                meters = hypot(*(x - y for x, y in zip(self.xy[a], self.xy[b])))
                if meters == 0:
                    continue
                for name, start, end, excluded in (("forward", a, b, "-1"), ("reverse", b, a, "yes")):
                    if (one in {"yes", "true", "1"} and excluded == "yes") or one == excluded:
                        continue
                    edge = f"{way}:{index}:{name}"
                    if not inside and edge not in boundary_edges:
                        continue
                    self.edges[edge] = (start, end, way, meters)
                    self.after[start].append(edge)
        for rule in osm["mapped_restriction_relations"].values():
            self.add_rule(rule)
        self.stops = {}
        self.on_edge = defaultdict(list)

    @staticmethod
    def metric(xy):
        lon, lat = xy
        return ((lon - 126.95) * 111_320 * cos(radians(37.55)), (lat - 37.55) * 111_000)

    def admitted(self, tags):
        access = next((tags[key] for key in ("bus", "psv", "motor_vehicle", "vehicle", "access")
                       if key in tags), "yes")
        return access not in {"no", "private", "delivery", "customers", "agricultural",
                              "forestry", "destination"} and (
            tags.get("highway") != "service" or tags.get("service") in self.config["service_types"])

    def add_rule(self, rule):
        tags = rule["tags"]
        if {"bus", "psv"} & set(tags.get("except", "").replace(" ", "").split(";")):
            return
        kind = tags.get("restriction:bus", tags.get("restriction:psv", tags.get("restriction", "")))
        if not kind.startswith(("no_", "only_")):
            return
        roles = defaultdict(list)
        for member in rule["members"]:
            roles[member["role"]].append(member)
        via = roles["via"]
        if not roles["from"] or not roles["to"]:
            return
        if len(via) > 1:
            raise ValueError(f"Unsupported turn restriction: {rule}")
        for start in roles["from"]:
            targets = frozenset(m["ref"] for m in roles["to"])
            if not via:
                # Clipped relations sometimes omit the via node. Apply the rule
                # at each junction still shared by the from and to ways.
                junctions = self.way_nodes.get(start["ref"], set()).intersection(
                    set().union(*(self.way_nodes.get(target, set()) for target in targets)))
                for junction in junctions:
                    self.node_rules[start["ref"], junction].append((kind, targets))
            elif via[0]["type"] == "node":
                self.node_rules[start["ref"], via[0]["ref"]].append((kind, targets))
            elif via[0]["type"] == "way":
                self.way_rules[start["ref"], via[0]["ref"]].append((kind, targets))

    def next_state(self, state, outgoing):
        incoming, previous_way = state
        a, b, old_way, _ = self.edges[incoming]
        _, c, new_way, _ = self.edges[outgoing]
        if not self.config["allow_u_turn"] and a == c:
            return None
        for rule, targets in self.node_rules.get((old_way, b), ()):
            matches = new_way in targets
            if rule == "no_u_turn" and targets == {old_way}:
                matches = matches and a == c
            if (rule.startswith("no_") and matches) or (rule.startswith("only_") and not matches):
                return None
        if new_way != old_way:
            for rule, targets in self.way_rules.get((previous_way, old_way), ()):
                if (new_way in targets) == rule.startswith("no_"):
                    return None
            previous_way = old_way
        # Only a preceding way referenced by a via-way restriction affects the future.
        if (previous_way, new_way) not in self.way_rules:
            previous_way = None
        return outgoing, previous_way

    def replay(self, arrival, edges):
        for edge in edges[1:]:
            arrival = self.next_state(arrival, edge)
            if arrival is None:
                return None
        return arrival

    def walking(self, xy):
        distance, index = self.walk_index.query(np.array([*xy, 1]) @ self.transform)
        return self.walk_ids[index], float(distance)

    def offset(self, xy, edge):
        a, b, _, length = self.edges[edge]
        x, y = self.xy[a]
        dx, dy = self.xy[b][0] - x, self.xy[b][1] - y
        fraction = max(0, min(1, ((xy[0] - x) * dx + (xy[1] - y) * dy) / length**2))
        return fraction * length, hypot(x + fraction * dx - xy[0], y + fraction * dy - xy[1])

    def add_stop(self, stop, edge, xy, walk, covers, proposal=False):
        offset, _ = self.offset(xy, edge)
        self.stops[stop] = Stop(stop, edge, offset, xy, walk, frozenset(covers), proposal)
        self.on_edge[edge].append(stop)

    @lru_cache(maxsize=8192)
    def paths(self, stop_id, arrival, limit):
        """Shortest path per destination and arrival-turn state."""
        stop = self.stops[stop_id]
        serial = count()
        queue = [(0., next(serial), arrival, (stop.edge,), stop.offset)]
        distance = {}
        results = defaultdict(dict)
        speed = self.config["new_bus_speed_kmh"] / .06
        while queue:
            cost, _, state, edges, offset = heappop(queue)
            edge = state[0]
            _, end, _, length = self.edges[edge]
            for dest in self.on_edge[edge]:
                meters = cost + self.stops[dest].offset - offset
                if dest != stop_id and self.stops[dest].offset >= offset and meters <= limit:
                    old = results[dest].get(state)
                    if old is None or meters < old.meters:
                        results[dest][state] = Path(edges, meters, meters / speed, state)
            end_cost = cost + length - offset
            if end_cost > limit + 1e-8:
                continue
            for next_edge in self.after.get(end, ()):
                new_state = self.next_state(state, next_edge)
                if new_state is not None and end_cost < distance.get(new_state, float("inf")):
                    distance[new_state] = end_cost
                    heappush(queue, (end_cost, next(serial), new_state, (*edges, next_edge), 0.))
        return {key: tuple(paths.values()) for key, paths in results.items()}
