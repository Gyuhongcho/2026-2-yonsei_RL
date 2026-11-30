"""Prepare road references and unverified curb locations without building bus routes."""
from collections import defaultdict
from math import isfinite

import networkx as nx
from shapely.geometry import LineString, Point

from experiment_roads import geometry_slice, in_bounds


MOTOR_WAYS = {"primary", "secondary", "tertiary", "residential", "unclassified",
              "living_street", "service", "primary_link", "secondary_link", "tertiary_link"}
BOUNDARY_MAP_TOLERANCE_M = 10
ACCESS_MAP_TOLERANCE_M = 20
STATION_INTERVAL_M = 100


def osm_edges(osm, project):
    coords = {key: project.transform(*xy) for key, xy in osm["nodes_wgs84"].items()}
    result = {}
    neighbors = defaultdict(set)
    for way_id, way in sorted(osm["highway_ways"].items()):
        tags = way["tags"]
        if tags["highway"] not in MOTOR_WAYS:
            continue
        refs = way["nodes"]
        for i, (a, b) in enumerate(zip(refs, refs[1:])):
            if a == b or a not in coords or b not in coords or coords[a] == coords[b]:
                continue
            key = f"{way_id}:{i}"
            result[key] = (a, b, LineString((coords[a], coords[b])), way_id, tags)
            neighbors[a].add(b)
            neighbors[b].add(a)
    return result, neighbors


def scope_edges(edges, neighbors, site, anchors):
    """Identify mapped road sections near the boundary and to the first road junction."""
    near = site.boundary.buffer(BOUNDARY_MAP_TOLERANCE_M)
    scope = {key for key, row in edges.items() if row[2].intersects(near)}
    by_node = defaultdict(list)
    for key, (a, b, _line, _way, _tags) in edges.items():
        by_node[a].append(key)
        by_node[b].append(key)
    attached = {}
    for label, anchor in sorted(anchors.items()):
        point = Point(anchor["xy"])
        distance, key = min((row[2].distance(point), key) for key, row in edges.items())
        if distance > ACCESS_MAP_TOLERANCE_M:
            attached[label] = {"status": "no_road_within_map_tolerance", "distance_m": round(distance, 2)}
            continue
        attached[label] = {"edge": key, "status": "estimated_road_attachment", "distance_m": round(distance, 2)}
        scope.add(key)
        for end in edges[key][:2]:
            current, previous = end, key
            visited = {key}
            while len(neighbors[current]) == 2:
                following = [item for item in by_node[current] if item not in visited and item != previous]
                if len(following) != 1:
                    break
                previous = following[0]
                visited.add(previous)
                scope.add(previous)
                a, b = edges[previous][:2]
                current = b if a == current else a
    return scope, attached


def directed_edges_for_scope(edges, scope):
    groups = defaultdict(dict)
    for key in sorted(scope):
        a, b, line, way, tags = edges[key]
        road = tags.get("ref") or tags.get("name") or f"osm_way:{way}"
        oneway = tags.get("oneway")
        if oneway != "-1":
            groups[road][f"{key}:forward"] = (a, b, line, key, tags)
        if oneway not in {"yes", "true", "1"} and (
                tags.get("junction") != "roundabout" or oneway in {"no", "-1"}):
            groups[road][f"{key}:reverse"] = (b, a, line.reverse(), key, tags)
    return groups


def road_chains(group):
    incoming = defaultdict(list)
    outgoing = defaultdict(list)
    for key, (a, b, *_row) in group.items():
        outgoing[a].append(key)
        incoming[b].append(key)

    def onward(key):
        a, b = group[key][:2]
        eligible = [other for other in outgoing[b] if group[other][1] != a]
        return eligible[0] if len(eligible) == 1 else None

    proposals = {key: onward(key) for key in group}
    predecessors = defaultdict(list)
    for key, following in proposals.items():
        predecessors[following].append(key)
    unused = set(group)
    starts = sorted(group, key=lambda key: (len(predecessors[key]) == 1, group[key][0], key))
    for key in starts:
        if key not in unused:
            continue
        chain = []
        while key in unused:
            chain.append(key)
            unused.remove(key)
            following = proposals[key]
            if len(predecessors[following]) != 1:
                break
            key = following
        yield chain


def screen_points(osm, project, inverse, site, anchors, walk, snap, params):
    edges, neighbors = osm_edges(osm, project)
    scope, attached = scope_edges(edges, neighbors, site, anchors)
    groups = directed_edges_for_scope(edges, scope)
    foot = nx.Graph()
    speed = params["walk_m_per_min"]
    for a, b, meters in walk["edges"]:
        foot.add_edge(a, b, weight=meters / speed)
    paths = {name: nx.single_source_dijkstra_path_length(foot, row["walk"]["node"])
             for name, row in anchors.items()}
    rows = {}

    def add(directed_id, row, distance, reason):
        a, b, line, key, tags = row
        xy = line.interpolate(distance)
        identity = (directed_id, round(distance, 3))
        if identity in rows:
            rows[identity]["sources"].append(reason)
            return
        connection = snap(xy.coords[0], params["stop_connector_max_m"])
        estimated = {}
        if connection:
            for name, anchor in anchors.items():
                along = paths[name].get(connection["node"], float("inf"))
                if isfinite(along):
                    estimated[name] = round(along + (
                        connection["connector_m"] + anchor["walk"]["connector_m"]) / speed, 5)
        rows[identity] = {"id": f"{directed_id}:{distance:.3f}", "osm_edge": key,
                          "osm_way": edges[key][3], "direction_node_ids": [a, b],
                          "road_label": tags.get("name"),
                          "centerline_wgs84": list(inverse.transform(xy.x, xy.y)),
                          "curb_wgs84": None, "sources": [reason],
                          "road_tags": {tag: tags[tag] for tag in (
                              "highway", "oneway", "access", "bus", "width", "sidewalk") if tag in tags},
                          "approximated_walk_min_from_centerline": estimated,
                          "within_five_min_in_screen": any(
                              t <= params["service_maximum_walk_min"] for t in estimated.values()),
                          "bus_passage_status": "unconfirmed_for_exact_osm_direction",
                          "stopping_space_status": "unconfirmed",
                          "curb_to_footway_status": "unconfirmed", "admitted": False}

    for road, group in sorted(groups.items()):
        for chain in road_chains(group):
            cumulative = 0.0
            next_position = STATION_INTERVAL_M
            for key in chain:
                row = group[key]
                length = row[2].length
                while next_position <= cumulative + length:
                    add(key, row, next_position - cumulative, {
                        "kind": "100m", "road": road, "chain_start": chain[0], "chainage_m": next_position})
                    next_position += STATION_INTERVAL_M
                cumulative += length
                for name, attachment in attached.items():
                    if attachment.get("edge") == row[3]:
                        along = row[2].project(Point(anchors[name]["xy"]))
                        add(key, row, along, {"kind": "entrance_projection", "anchor": name})
    return {"scope_edge_count": len(scope), "candidate_interval_m": STATION_INTERVAL_M,
            "boundary_map_tolerance_m": BOUNDARY_MAP_TOLERANCE_M,
            "access_map_tolerance_m": ACCESS_MAP_TOLERANCE_M, "anchor_attachments": attached,
            "status": "survey_queue_only", "road_map_source": "OpenStreetMap, ODbL 1.0",
            "points": [rows[key] for key in sorted(rows)]}


def turnaround_evidence(profiles, bbox, terminal_refs):
    """Inventory observed markers and adjacent geometry without asserting route closure."""
    known = {(row["route_id"], row["sequence"]): row
             for rows in terminal_refs.values() for row in rows}
    rows = []
    for route, (source, points, matches, _lengths, historical) in sorted(profiles.items()):
        for i, match in enumerate(matches):
            ref = known.get((route, match.sequence))
            if not ref:
                continue
            previous = matches[i - 1] if i else None
            following = matches[i + 1] if i + 1 < len(matches) else None
            evidence = None
            if previous and following:
                pair = [(a.sequence, b.sequence, a.stop_id, b.stop_id)
                        for a, b in ((previous, match), (match, following))]
                geometry = geometry_slice(points, previous, following)
                if all(edge in historical for edge in pair) and all(in_bounds(p, bbox) for p in geometry):
                    evidence = {"previous_stop_id": previous.stop_id, "next_stop_id": following.stop_id,
                                "source": "TOPIS route geometry and matching stop-order subsequences",
                                "geometry_wgs84": geometry}
            rows.append({"stop_id": match.stop_id, **ref, "observed_continuation": evidence,
                         "approved_roundtrip_connection": False,
                         "status": "needs arrival/departure pairing and layover evidence"})
    return rows
