"""Freeze the common OSM search network used by both search methods."""
import argparse
import hashlib
import json
from pathlib import Path

from .__main__ import STAGE, load, load_network


DEFAULT_CONFIG = Path(__file__).with_name("config.json")
DEFAULT_OUTPUT = STAGE / "roundtrip/common_search_network.json"


def build_snapshot(config):
    env = load_network(config)
    roads = env.roads
    osm = load("osm_candidate_network.json")
    node_ids = sorted({node for edge in roads.edges.values() for node in edge[:2]})
    terminal_options = dict.fromkeys((state.site, state.outer) for state in env.starts)
    anchors = load("roundtrip/network.json")["site_anchors"]
    sources = ["osm_candidate_network.json", "roundtrip/network.json",
               "roundtrip/evidence_audit.json", "roundtrip/passenger_times.json"]
    if config.get("boundary_supplement"):
        sources.append(config["boundary_supplement"])
    return {
        "schema": "yeomni4-common-search-network-v1",
        "attribution": osm["attribution"],
        "license": "https://opendatacommons.org/licenses/odbl/1-0/",
        "status": "Modeled from OSM. Proposal stops and road-based turnarounds require field verification.",
        "config": config,
        "source_sha256": {
            name: hashlib.sha256((STAGE / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for name in sources
        },
        "local_xy": {
            "formula": "x=(longitude-126.95)*111320*cos(37.55 degrees), y=(latitude-37.55)*111000",
            "unit": "m",
        },
        "required_anchors": anchors,
        "node_columns": ["id", "longitude", "latitude", "x_m", "y_m"],
        "nodes": [[key, *roads.nodes_wgs84[key], *roads.xy[key]] for key in node_ids],
        "edge_columns": ["id", "from_node", "to_node", "osm_way", "length_m"],
        "directed_edges": [[key, *values] for key, values in roads.edges.items()],
        "stop_columns": ["id", "edge", "edge_offset_m", "x_m", "y_m", "walk_node",
                         "walk_connector_m", "covered_anchor_ids", "proposal"],
        "stops": [[stop.id, stop.edge, stop.offset, *stop.xy, *stop.walk,
                   sorted(stop.covers), stop.proposal] for stop in roads.stops.values()],
        "node_turn_rule_columns": ["from_way", "via_node", "restriction", "to_ways"],
        "node_turn_rules": [[a, via, kind, sorted(targets)]
                            for (a, via), rules in sorted(roads.node_rules.items()) for kind, targets in rules],
        "way_turn_rule_columns": ["from_way", "via_way", "restriction", "to_ways"],
        "way_turn_rules": [[a, via, kind, sorted(targets)]
                           for (a, via), rules in sorted(roads.way_rules.items()) for kind, targets in rules],
        "terminal_columns": ["site_outbound_departure", "site_return_arrival",
                             "outer_outbound_arrival", "outer_return_departure"],
        "terminal_pairs": [[*site, *outer] for site, outer in terminal_options],
    }


def encode(snapshot):
    """Keep each network row on a line for human inspection and compact diffs."""
    row_fields = {"nodes", "directed_edges", "stops", "node_turn_rules", "way_turn_rules", "terminal_pairs"}
    fields = []
    for key, value in snapshot.items():
        if key in row_fields:
            content = "[\n    " + ",\n    ".join(json.dumps(row, ensure_ascii=False) for row in value) + "\n  ]"
        else:
            content = json.dumps(value, ensure_ascii=False, separators=(", ", ": "))
        fields.append(f"  {json.dumps(key)}: {content}")
    return ("{\n" + ",\n".join(fields) + "\n}\n").encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true", help="Verify the stored snapshot without writing it")
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    snapshot = build_snapshot(config)
    payload = encode(snapshot)
    if args.check:
        if not args.output.exists() or args.output.read_bytes().replace(b"\r\n", b"\n") != payload:
            parser.exit(1, f"Common network differs from {args.output}\n")
    else:
        args.output.write_bytes(payload)
    print(f"{len(snapshot['directed_edges'])} edges, {len(snapshot['stops'])} stops, "
          f"{len(snapshot['terminal_pairs'])} terminal pairs")
    print(hashlib.sha256(payload).hexdigest(), args.output)


if __name__ == "__main__":
    main()
