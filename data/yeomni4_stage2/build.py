"""Build the Stage 2 local input snapshot from the source files in --raw.

The snapshot keeps empirical source layers separate from research assumptions.
Input names, download identifiers and hashes are in source_manifest.json.
"""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import io
import json
from pathlib import Path
from statistics import median
import xml.etree.ElementTree as ET
import zipfile

import openpyxl

BBOX = (126.934, 37.540, 126.961, 37.566)
DATES = tuple(f"202611{day:02}" for day in range(9, 14))
HUBS = {"이대", "아현", "애오개", "대흥", "공덕"}
HOURS = ("07", "08")


def in_bounds(lon, lat):
    return lon is not None and lat is not None and BBOX[0] <= lon <= BBOX[2] and BBOX[1] <= lat <= BBOX[3]


def workbook_rows(path):
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        rows = iter(book.active.values)
        headers = next(rows)
        yield from (dict(zip(headers, row)) for row in rows)
    finally:
        book.close()


def zip_rows(path, row_prefix=None):
    with zipfile.ZipFile(path) as archive:
        member = next(name for name in archive.namelist() if name.lower().endswith(".csv"))
        with archive.open(member) as sample:
            line = sample.readline()
        try:
            line.decode("utf-8-sig")
            encoding = "utf-8-sig"
        except UnicodeDecodeError:
            encoding = "cp949"
        with io.TextIOWrapper(archive.open(member), encoding=encoding) as stream:
            if row_prefix is None:
                yield from csv.DictReader(stream)
            else:
                header = next(csv.reader([next(stream)]))
                rows = csv.reader(line for line in stream if line.startswith(row_prefix))
                yield from (dict(zip(header, row)) for row in rows)


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")


def load_bus_data(raw, hours=HOURS):
    all_stops = {
        str(row["NODE_ID"]): [row["정류소명"], row["X좌표"], row["Y좌표"], row["정류소타입"], str(row["ARS_ID"])]
        for row in workbook_rows(raw / "stops.xlsx") if row["NODE_ID"] is not None
    }
    local_ids = {key for key, row in all_stops.items() if in_bounds(row[1], row[2])}
    routes = defaultdict(list)
    for row in workbook_rows(raw / "routes.xlsx"):
        if row["ROUTE_ID"] is not None and row["NODE_ID"] is not None:
            routes[str(row["ROUTE_ID"])].append((int(row["순번"]), str(row["NODE_ID"])))
    local_routes = {
        route: sorted(rows) for route, rows in routes.items()
        if any(node in local_ids for _, node in rows)
    }
    stop_ids = local_ids | {node for rows in local_routes.values() for _, node in rows}
    edges = {
        (route, str(seq), str(next_seq), origin, destination)
        for route, rows in local_routes.items()
        for (seq, origin), (next_seq, destination) in zip(rows, rows[1:])
        if next_seq == seq + 1
    }
    local_edges = {key for key in edges if key[-2] in local_ids and key[-1] in local_ids}
    times = defaultdict(list)
    matched_dates = set()
    time_rows = 0
    for row in zip_rows(raw / "travel.zip"):
        day = row["기준_날짜"]
        if day not in DATES:
            continue
        key = tuple(row[name] for name in (
            "노선_ID", "출발_정류장_순서", "도착_정류장_순서", "출발_정류장_ID", "도착_정류장_ID"))
        if key not in edges:
            continue
        time_rows += 1
        matched_dates.add(day)
        for hour in hours:
            value = float(row[f"운행시간_{hour}시"] or 0)
            if value > 0:
                times[key].append((day, hour, value))
    headway_headers = []
    if (raw / "headway.xlsx").exists():
        headway_headers = list(next(workbook_rows(raw / "headway.xlsx")))
    return {
        "stop_columns": ["name", "lon", "lat", "source_stop_type", "ars_id"],
        "stops": {key: all_stops[key] for key in sorted(stop_ids & all_stops.keys())},
        "local_stop_ids": sorted(local_ids),
        "route_stops": dict(sorted(local_routes.items())),
        "section_columns": ["route_id", "from_sequence", "to_sequence", "from_node_id", "to_node_id",
                            "positive_source_value_count", "median_source_value", "values_date_hour_source_unit"],
        "section_times": [[*key, len(values), median(v for _, _, v in values), values]
                          for key, values in sorted(times.items())],
        "timing_unit_status": "unconfirmed; source numeric values retained, no zero imputation",
        "coverage": {"stops_in_bounds": len(local_ids), "routes_touching_bounds": len(local_routes),
                     "route_stops_missing_master": len(stop_ids - all_stops.keys()),
                     "sections_all": len(edges), "sections_all_timed": len(times),
                     "sections_in_bounds": len(local_edges), "sections_in_bounds_timed": len(local_edges & times.keys()),
                     "timing_rows_matched": time_rows, "timing_dates": sorted(matched_dates),
                     "route_id_file_columns": headway_headers},
    }


def load_rail_data(raw):
    with (raw / "rail.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream)
        source_columns = next(rows)
        rails = []
        for code, name, line, lon, lat, *_ in (row for row in rows if row):
            try:
                lon, lat = float(lon), float(lat)
            except ValueError:
                continue
            if in_bounds(lon, lat):
                rails.append([code.zfill(4), name, line, lon, lat])
    hubs = [[*station, station[1].split("(", 1)[0]] for station in rails if station[1].split("(", 1)[0] in HUBS]
    return {"columns": ["source_numeric_station_code", "name", "line", "lon", "lat"],
            "source_columns": source_columns, "stations": rails, "hub_centers": hubs,
            "hub_center_extra_column": "canonical_hub_name"}


def load_demand(raw, bus):
    local_ids = set(bus["local_stop_ids"])
    matches = defaultdict(int)
    coverage = {}
    for day in DATES:
        path = raw / f"od_{int(day[-2:])}.zip"
        counts = Counter()
        for row in zip_rows(path):
            assert row["기준_날짜"] == day, "OD date mismatch"
            origin, destination = row["승차_정류장/역사_ID"], row["하차_정류장/역사_ID"]
            if origin not in local_ids:
                continue
            counts["rows_local_bus_origin"] += 1
            counts["rows_destination_id_missing"] += destination in ("", "-")
            if destination not in local_ids:
                continue
            for hour in HOURS:
                cell = row[f"승객_수_{hour}시"]
                if cell and int(cell) > 0:
                    matches[day, hour, origin, destination] += int(cell)
        coverage[day] = dict(counts)
    living = defaultdict(float)
    for row in zip_rows(raw / "living.zip", row_prefix=("11440610,", '"11440610",')):
        source_departure = row["st_time_cd"].strip()
        hour = source_departure[:2] if len(source_departure) == 4 else source_departure.zfill(2)
        if row["o_admdong_cd"] == "11440610" and hour in HOURS and row["cnt"] not in ("", "*"):
            key = row["etl_ymd"], hour, row["d_admdong_cd"], row["move_trans"]
            living[key] += float(row["cnt"])
    return {
        "bus_od_columns": ["date", "hour", "origin_node_id", "destination_node_id", "published_passengers"],
        "local_bus_to_bus_od": [[*key, total] for key, total in sorted(matches.items())],
        "bus_od_coverage": coverage,
        "living_od_columns": ["source_etl_date", "departure_hour", "destination_administrative_code",
                              "source_mode_code", "published_estimated_movements"],
        "yeomni_administrative_od_20261029": [[*key, round(total, 3)] for key, total in sorted(living.items())],
        "future_site_grid_od": None,
    }


def load_osm(raw):
    features = {"node": {}, "way": {}, "relation": {}}
    paths = sorted(raw.glob("osm_*.xml"))
    if len(paths) != 9:
        raise ValueError("Expected nine map tiles")
    for path in paths:
        for item in ET.parse(path).getroot():
            if item.tag in features:
                features[item.tag][item.attrib["id"]] = item
    roads = {}
    for key, way in features["way"].items():
        tags = {tag.get("k"): tag.get("v") for tag in way.findall("tag")}
        if "highway" in tags:
            roads[key] = {"nodes": [n.attrib["ref"] for n in way.findall("nd")], "tags": tags}
    node_ids = {node for way in roads.values() for node in way["nodes"]}
    nodes = {}
    entrances = {}
    for key, node in features["node"].items():
        coordinates = [float(node.attrib["lon"]), float(node.attrib["lat"])]
        tags = {tag.get("k"): tag.get("v") for tag in node.findall("tag")}
        if key in node_ids:
            nodes[key] = coordinates
        if tags.get("railway") == "subway_entrance" and in_bounds(*coordinates):
            entrances[key] = {"lon_lat": coordinates, "tags": tags}
    turns = {}
    for key, relation in features["relation"].items():
        tags = {tag.get("k"): tag.get("v") for tag in relation.findall("tag")}
        if tags.get("type", "").startswith("restriction"):
            turns[key] = {"members": [m.attrib for m in relation.findall("member")], "tags": tags}
    return {"attribution": "© OpenStreetMap contributors, ODbL 1.0 https://www.openstreetmap.org/copyright",
            "status": "Candidate map observations. No tag is treated as verified permission for buses.",
            "nodes_wgs84": nodes, "highway_ways": roads, "mapped_restriction_relations": turns,
            "subway_entrance_points": entrances,
            "coverage": {"tiles": len(paths), "mapped_highway_ways": len(roads), "mapped_nodes": len(nodes),
                         "mapped_restriction_relations": len(turns), "mapped_subway_entrances": len(entrances),
                         "referenced_nodes_missing_geometry": len(node_ids - nodes.keys())}}




def load_supplementary_timing(raw, bus, rail, hours=HOURS):
    local_stops = set(bus["local_stop_ids"])
    stop_tuples = {(route, str(seq), node) for route, stops in bus["route_stops"].items()
                   for seq, node in stops if node in local_stops}
    counts = []
    for row in zip_rows(raw / "bus_run_counts.zip"):
        key = row["노선_ID"], row["정류장_순서"], row["정류장_ID"]
        if row["기준_날짜"] not in DATES or key not in stop_tuples:
            continue
        for hour in hours:
            observed = row[f"버스운행횟수_{hour}시"]
            if observed:
                counts.append([row["기준_날짜"], hour, *key, int(observed)])

    station_ids = {station[0] for station in rail["stations"]}
    train_schedule = []
    for row in source_csv_rows(raw / "rail_schedule.csv"):
        if row["SI_ID"].zfill(4) in station_ids and any(row[field][:2] in hours for field in ("STT", "EDT")):
            train_schedule.append([row[field] for field in (
                "LINE", "SI_ID", "STATION_NM", "WEEKTAG", "INOUTTAG", "TRAIN_NO", "STT", "EDT")])
    standard_times = list(source_csv_rows(raw / "rail_standard_section_times.csv"))
    return {"bus_counts_columns": ["date", "hour", "route_id", "stop_sequence", "node_id", "published_count"],
            "bus_counts": sorted(counts),
            "rail_schedule_columns": ["LINE", "SI_ID", "STATION_NM", "WEEKTAG", "INOUTTAG", "TRAIN_NO", "STT", "EDT"],
            "rail_schedule_20250930": train_schedule,
            "rail_standard_times_20240810": standard_times,
            "status": "Counts are not timed headways. Rail timetables are reference vintages, not 2026 observations."}


def source_csv_rows(path):
    with path.open("rb") as stream:
        line = stream.readline()
    try:
        line.decode("utf-8-sig")
        encoding = "utf-8-sig"
    except UnicodeDecodeError:
        encoding = "cp949"
    with path.open(encoding=encoding, newline="") as stream:
        yield from csv.DictReader(stream)


def load_planning_area(raw):
    import shapefile
    from pyproj import CRS, Transformer

    with zipfile.ZipFile(raw / "seoulplan.zip") as archive:
        def read_layer(suffix):
            return archive.read(next(name for name in archive.namelist() if name.endswith(suffix)))

        project = shapefile.Reader(shp=io.BytesIO(read_layer(".shp")),
                                   dbf=io.BytesIO(read_layer(".dbf")), encoding="cp949")
        source_crs = CRS.from_wkt(read_layer(".prj").decode("ascii"))
        match, = [entry for entry in project.iterShapeRecords()
                  if entry.record["PRESENT_SN"] == "11440UQ120PS202605210001"]
    assert match.record["DGM_NM"] == "염리4" and match.record["DGM_AR"] == 48423
    reference = match.shape.__geo_interface__
    transform = Transformer.from_crs(source_crs, 4326, always_xy=True)

    def convert(coordinates):
        if isinstance(coordinates[0], (int, float)):
            return [round(value, 8) for value in transform.transform(*coordinates)]
        return [convert(group) for group in coordinates]

    return {"type": "Feature", "geometry": {"type": reference["type"],
              "coordinates": convert(reference["coordinates"])},
            "properties": {"name": "염리4", "source_id": match.record["PRESENT_SN"],
                           "source_crs_epsg": source_crs.to_epsg(), "source_area_m2": match.record["SHAPE_AREA"],
                           "notice_area_m2": 48423, "source_reference_date": "2026-09-01",
                           "status": "official planning reference geometry, legal boundary not certified",
                           "source": "https://data.seoul.go.kr/dataList/OA-22712/F/1/datasetView.do"}}


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path(__file__).parent)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    bus = load_bus_data(args.raw)
    rail = load_rail_data(args.raw)
    demand = load_demand(args.raw, bus)
    osm = load_osm(args.raw)
    planning_area = load_planning_area(args.raw)
    timing = load_supplementary_timing(args.raw, bus, rail)
    write_json(args.output / "supplementary_timing.json", timing)
    write_json(args.output / "redevelopment_reference.geojson", planning_area)
    assert {row[-1] for row in rail["hub_centers"]} == HUBS
    assert set(bus["coverage"]["timing_dates"]) == set(DATES)
    assert demand["local_bus_to_bus_od"] and demand["yeomni_administrative_od_20261029"]
    for name, data in (("bus", bus), ("rail", rail), ("demand", demand), ("osm_candidate_network", osm)):
        write_json(args.output / f"{name}.json", data)
    report = {"bbox_wgs84": BBOX, "dates": DATES, "hours": HOURS, "bus": bus["coverage"],
              "osm": osm["coverage"], "hub_centers": rail["hub_centers"],
              "site_reference": planning_area["properties"],
              "bus_run_count_rows": len(timing["bus_counts"]),
              "rail_schedule_rows_20250930": len(timing["rail_schedule_20250930"]),
              "rail_standard_times_rows_20240810": len(timing["rail_standard_times_20240810"]),
              "bus_od_rows": len(demand["local_bus_to_bus_od"]),
              "bus_od_passengers": sum(row[-1] for row in demand["local_bus_to_bus_od"]),
              "administrative_od_rows": len(demand["yeomni_administrative_od_20261029"]),
              "administrative_od_estimated_movements": round(sum(row[-1] for row in demand["yeomni_administrative_od_20261029"]), 3),
              "raw_sha256": {p.name: sha256(p) for p in sorted(args.raw.iterdir())
                             if p.suffix in {".zip", ".xlsx", ".xml", ".csv", ".pdf"}}}
    write_json(args.output / "coverage.json", report)
    print(json.dumps({key: value for key, value in report.items() if key != "raw_sha256"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
