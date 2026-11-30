"""Geographic inputs and explicitly modeled demand for the Stage 2 experiment."""
from collections import defaultdict
import csv
import json
from math import floor
import xml.etree.ElementTree as ET

import networkx as nx
import numpy as np
from scipy.spatial import cKDTree
from shapely import transform
from shapely.geometry import Point, Polygon, box, shape
from shapely.ops import nearest_points


WALK_TYPES = {"footway", "pedestrian", "path", "steps", "living_street", "residential",
              "service", "unclassified", "tertiary", "secondary", "primary", "track"}
PRIVATE = {"no", "private"}
RESIDENTIAL = {"apartments", "residential", "house", "detached", "dormitory", "terrace",
               "semidetached_house"}


def tag_values(item):
    return {tag.get("k"): tag.get("v") for tag in item.findall("tag")}


def walking_and_housing(raw, projector, area, grace_m):
    nodes, ways, entrances = {}, {}, {}
    for file in sorted(raw.glob("osm_*.xml")):
        root = ET.parse(file).getroot()
        for item in root.iterfind("node"):
            node_id = item.get("id")
            nodes[node_id] = projector.transform(float(item.get("lon")), float(item.get("lat")))
            tags = tag_values(item)
            if tags.get("railway") == "subway_entrance" and tags.get("access") not in PRIVATE:
                entrances[node_id] = (nodes[node_id], tags)
        for item in root.iterfind("way"):
            tags = tag_values(item)
            if "highway" in tags or tags.get("building") in RESIDENTIAL or tags.get("landuse") == "residential":
                ways[item.get("id")] = ([n.get("ref") for n in item.findall("nd")], tags)

    edges = {}
    residences = []
    surrounding = area.buffer(grace_m)
    for refs, tags in ways.values():
        pathway = tags.get("highway")
        walk_allowed = tags.get("foot") not in PRIVATE and tags.get("access") not in PRIVATE
        if pathway in WALK_TYPES and walk_allowed and tags.get("sidewalk") != "separate":
            for a, b in zip(refs, refs[1:]):
                if a not in nodes or b not in nodes or a == b:
                    continue
                pa, pb = nodes[a], nodes[b]
                if not surrounding.covers(Point(pa)) or not surrounding.covers(Point(pb)):
                    continue
                distance = float(np.linalg.norm(np.subtract(pa, pb)))
                if distance > 0:
                    edges[tuple(sorted((a, b)))] = distance
        if (tags.get("building") in RESIDENTIAL or tags.get("landuse") == "residential") and (
                len(refs) > 3 and refs[0] == refs[-1] and all(n in nodes for n in refs)):
            geometry = Polygon([nodes[n] for n in refs]).buffer(0).intersection(area)
            if geometry.area > 0:
                residences.append(geometry)
    used = {node for edge in edges for node in edge}
    network = nx.Graph()
    network.add_edges_from(edges)
    major = max(nx.connected_components(network), key=len)
    walk_edges = [[a, b, round(length, 3)] for (a, b), length in sorted(edges.items())
                  if a in major and b in major]
    return {"nodes": {n: nodes[n] for n in sorted(used & major)}, "edges": walk_edges,
            "discarded_disconnected_nodes": len(used - major)}, residences, entrances


def make_snapper(nodes):
    keys = list(nodes)
    tree = cKDTree(list(nodes.values()))

    def snap(point, max_m):
        distance, nearest = tree.query(point)
        if distance <= max_m:
            return {"node": keys[int(nearest)], "connector_m": round(float(distance), 3)}
        return None
    return snap


def to_projected(geometry, projector):
    return transform(geometry, projector.transform, interleaved=False)


def project_area(bbox, projector):
    return to_projected(box(*bbox), projector)


def site_anchors(site, snap, params):
    # Reading from Seoul Gazette 4112 printed page 409, lower map. These
    # normalized positions identify the two ends of the green planned passage.
    xmin, ymin, xmax, ymax = site.bounds
    marks = {"north_passage": (.21, .98), "southeast_passage": (.76, .20)}
    result = {}
    for key, (px, py) in marks.items():
        guess = Point(xmin + px * (xmax - xmin), ymin + py * (ymax - ymin))
        point = nearest_points(site.boundary, guess)[0].coords[0]
        connection = snap(point, params["anchor_connector_max_m"])
        if not connection:
            raise ValueError(f"Unmapped planned representative entrance {key}")
        result[key] = {"xy": list(point), "walk": connection,
                       "status": "planning drawing proxy, not a surveyed entrance"}
    return result


def grid_cells(area, grid_m):
    xmin, ymin, xmax, ymax = area.bounds
    for col in range(floor(xmin / grid_m), floor(xmax / grid_m) + 1):
        for row in range(floor(ymin / grid_m), floor(ymax / grid_m) + 1):
            cell = box(col * grid_m, row * grid_m, (col + 1) * grid_m, (row + 1) * grid_m)
            if cell.intersects(area):
                yield f"{col}:{row}", cell


def residential_points(residences, site, snap, params):
    found = {}
    total = defaultdict(float)
    for shape_ in residences:
        for key, cell in grid_cells(shape_, params["grid_m"]):
            patch = shape_.intersection(cell).difference(site)
            if patch.area <= 0:
                continue
            total[key] += patch.area
            point = patch.representative_point().coords[0]
            connection = snap(point, params["analysis_connector_max_m"])
            if connection and (key not in found or patch.area > found[key]["mapped_patch_m2"]):
                found[key] = {"xy": list(point), "walk": connection, "mapped_patch_m2": round(patch.area, 3)}
    return {k: row for k, row in sorted(found.items()) if total[k] >= params["residential_min_area_m2"]}


def resident_households(raw):
    with (raw / "resident_households_202610.csv").open(encoding="cp949", newline="") as f:
        rows = list(csv.reader(f))
    result, = [row for row in rows if "(1144061000)" in row[0]]
    return int(result[2].replace(",", ""))


def demand_geography(raw, site, area, anchors, snap, projector, params, include_unmapped=False):
    boundaries = json.loads((raw / "administrative_boundaries_20261001.geojson").read_text(encoding="utf-8"))
    neighborhoods = {}
    for feature in boundaries["features"]:
        props = feature["properties"]
        if props["sido"] != "11":
            continue
        geom = to_projected(shape(feature["geometry"]).buffer(0), projector)
        clip = geom.intersection(area).difference(site)
        if clip.area > 0:
            code = props["adm_cd2"][:8]
            neighborhoods[code] = (props["adm_nm"], geom, clip)
    destinations = {}
    for code, (name, geom, clip) in sorted(neighborhoods.items()):
        point = clip.representative_point().coords[0]
        connection = snap(point, params["analysis_connector_max_m"])
        if connection or include_unmapped:
            destinations[code] = {"name": name, "xy": list(point), "walk": connection,
                                  "within_area_fraction": clip.area / geom.area}
    origins = {}
    for grid, cell in grid_cells(site, params["grid_m"]):
        portion = cell.intersection(site)
        if portion.area < params["site_min_grid_overlap_m2"]:
            continue
        point = portion.representative_point()
        gate = min(anchors, key=lambda key: point.distance(Point(anchors[key]["xy"])))
        access = anchors[gate]["walk"]
        origins[grid] = {"xy": list(point.coords[0]), "anchor": gate,
                         "walk": {"node": access["node"], "connector_m": round(
                             access["connector_m"] + point.distance(Point(anchors[gate]["xy"])), 3)},
                         "area_m2": portion.area}
    return origins, destinations


def make_demand(raw, local_demand, site, area, anchors, snap, projector, params):
    origins, destinations = demand_geography(raw, site, area, anchors, snap, projector, params)
    origin_area = sum(row["area_m2"] for row in origins.values())
    current = defaultdict(float)
    for _, hour, destination, _, flow in local_demand["yeomni_administrative_od_20261029"]:
        current[hour, destination] += flow
    households = resident_households(raw)
    totals = {hour: sum(flow for (h, _), flow in current.items() if h == hour) for hour in ("07", "08")}
    # The ADMI aggregate counts all modes and activities. Used as a proxy for
    # morning departures per registered household, not observed resident-only trips.
    scenarios = {}
    for label, scenario in params["demand_scenarios"].items():
        scale = params["planned_households"] * scenario["occupancy"] * scenario["rate_factor"] / households
        flows = [[grid, destination, hour, round(count * scale * row["area_m2"] / origin_area
                  * destinations[destination]["within_area_fraction"], 6)]
                 for grid, row in origins.items() for (hour, destination), count in sorted(current.items())
                 if destination in destinations and count > 0]
        scenarios[label] = {"occupancy": scenario["occupancy"], "rate_factor": scenario["rate_factor"],
                            "od": flows, "all_destination_departures": sum(totals.values()) * scale,
                            "within_area_departures": sum(flow[-1] for flow in flows)}
    return {"origins": origins, "destinations": destinations, "scenarios": scenarios,
            "columns": ["origin_grid", "destination_administrative_code", "departure_hour", "estimated_trips"],
            "resident_households_202610": households, "observed_origin_dong_totals": totals,
            "household_trip_rate_proxy": sum(totals.values()) / households}


def model_hubs(rail, entrances, snap, projector, params):
    centers = defaultdict(list)
    for _id, name, _line, lon, lat in rail["stations"]:
        centers[name.split("(", 1)[0]].append(projector.transform(lon, lat))
    hubs = defaultdict(list)
    for id_, (point, tags) in sorted(entrances.items()):
        ranked = sorted((min(Point(center).distance(Point(point)) for center in positions), station)
                        for station, positions in centers.items())
        distance, station = ranked[0]
        if distance > params["hub_entrance_max_station_distance_m"]:
            continue
        if ranked[1][0] - distance < params["hub_disambiguation_margin_m"]:
            continue
        connection = snap(point, params["hub_entrance_connector_max_m"])
        if connection:
            hubs[station].append({"osm_entrance_id": id_, "exit_ref": tags.get("ref"),
                                  "xy": list(point), "walk": connection,
                                  "center_distance_m": round(distance, 2),
                                  "station_link_method": "nearest_station_center_with_margin"})
    return dict(hubs)
