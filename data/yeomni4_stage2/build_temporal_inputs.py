"""Keep dated demand and evaluator-only bus measurements in separate files."""
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
import gzip
import io
from math import isfinite
from pathlib import Path
from zipfile import ZipFile

from build import write_json
from build_experiment import read, sha256
from fetch_temporal_inputs import HOLIDAYS, expected_days


HOURS = ("07", "08", "18", "19")
YEOMNI = "11440610"
YEOMNI_BYTES = YEOMNI.encode()
SPLITS = ("train", "validation", "test")
# Seoul-wide departures on 2026-10-27 02-12h are 0.82-0.88x the adjacent weekdays and recover from 14h.
# The affected study hours are removed from the main OD files and kept only for sensitivity analysis.
MEASUREMENT_ANOMALIES = {("20261027", "07"): "suspected_collection_anomaly",
                         ("20261027", "08"): "suspected_collection_anomaly"}


def split_for(day):
    if day <= "20261008":
        return "train"
    if day <= "20261016":
        return "validation"
    return "test"


def departure_hour(clock):
    clock = clock.strip()
    return clock.zfill(4)[:2] if len(clock) > 2 else clock.zfill(2)


def living_rows(raw_file):
    with ZipFile(raw_file) as archive:
        filename, = [name for name in archive.namelist() if name.lower().endswith(".csv")]
        with archive.open(filename) as stream:
            header = next(csv.reader([stream.readline().decode("utf-8-sig")]))
            if header[:2] != ["o_admdong_cd", "d_admdong_cd"]:
                raise ValueError(f"Unexpected OD schema: {raw_file}")
            lines = (line.decode("utf-8") for line in stream if YEOMNI_BYTES in line[:24])
            day = Path(filename).stem.rsplit("_", 1)[-1]
            totals = defaultdict(float)
            incomplete = set()
            seen = set()
            for row in csv.DictReader(lines, fieldnames=header):
                if row["etl_ymd"] != day:
                    raise ValueError(f"Mismatched observation date: {raw_file}")
                out, dest = row["o_admdong_cd"], row["d_admdong_cd"]
                hour = departure_hour(row["st_time_cd"])
                if hour in HOURS[:2] and out == YEOMNI:
                    direction, code = "outbound", dest
                elif hour in HOURS[2:] and dest == YEOMNI:
                    direction, code = "inbound", out
                else:
                    continue
                key = hour, direction, code
                identity = tuple(row[name] for name in header)
                if identity in seen:
                    continue
                seen.add(identity)
                value = row["cnt"].strip()
                if value in {"", "*"}:
                    incomplete.add(key)
                else:
                    number = float(value)
                    if not isfinite(number) or number < 0:
                        raise ValueError(f"Invalid flow in {raw_file}")
                    totals[key] += number
    return day, [(day, *key, None if key in incomplete else round(totals[key], 6),
                  "suppressed_or_missing" if key in incomplete else "published_sum")
                 for key in sorted(totals.keys() | incomplete)]


def stream_csv(archive, member):
    with archive.open(member) as stream:
        sample = stream.readline()
        try:
            sample.decode("utf-8-sig")
            encoding = "utf-8-sig"
        except UnicodeDecodeError:
            encoding = "cp949"
        stream.seek(0)
        yield from csv.DictReader(io.TextIOWrapper(stream, encoding=encoding))


def traffic_keys(bus):
    routes = bus["route_stops"]
    stops = set(bus["local_stop_ids"])
    segments = {(route, str(i), str(j), a, b)
                for route, rows in routes.items() for (i, a), (j, b) in zip(rows, rows[1:])
                if j == i + 1}
    boards = {(route, str(i), stop) for route, rows in routes.items() for i, stop in rows if stop in stops}
    return segments, boards


def traffic_rows(raw, sources, dataset, allowed_keys, days, writer):
    if dataset == "OA-21217":
        prefix = "\uC6B4\uD589\uC2DC\uAC04"
        columns = ("\uB178\uC120_ID", "\uCD9C\uBC1C_\uC815\uB958\uC7A5_\uC21C\uC11C",
                   "\uB3C4\uCC29_\uC815\uB958\uC7A5_\uC21C\uC11C", "\uCD9C\uBC1C_\uC815\uB958\uC7A5_ID", "\uB3C4\uCC29_\uC815\uB958\uC7A5_ID")
    else:
        prefix = "\uBC84\uC2A4\uC6B4\uD589\uD69F\uC218"
        columns = ("\uB178\uC120_ID", "\uC815\uB958\uC7A5_\uC21C\uC11C", "\uC815\uB958\uC7A5_ID")
    field_by_hour = {h: f"{prefix}_{h}\uC2DC" for h in HOURS}
    days = set(days)
    coverage = defaultdict(Counter)
    for item in sorted(sources, key=lambda row: row["published_name"]):
        is_september_monthly = item["published_name"].endswith("_202609.zip")
        with ZipFile(raw / item["file"]) as archive:
            for member in sorted(item["csv_members"]):
                for row in stream_csv(archive, member):
                    day = row["\uAE30\uC900_\uB0A0\uC9DC"].replace("-", "")
                    if day not in days or day.startswith("202609") != is_september_monthly:
                        continue
                    key = tuple(row[column] for column in columns)
                    if key not in allowed_keys:
                        continue
                    for hour, field in field_by_hour.items():
                        value = row[field].strip()
                        number = float(value) if value not in {"", "*"} else 0
                        if number > 0:
                            writer.writerow((day, hour, *key, value))
                            coverage[day][hour] += 1
    return {day: {h: coverage[day][h] for h in HOURS} for day in sorted(days)}


def write_gzip_csv(path, header, write_rows):
    temporary = path.with_suffix(".part")
    with temporary.open("wb") as raw:
        with gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as zipped:
            with io.TextIOWrapper(zipped, encoding="utf-8", newline="") as text:
                writer = csv.writer(text, lineterminator="\n")
                writer.writerow(header)
                result = write_rows(writer)
    temporary.replace(path)
    return result


def write_living(rows, writer):
    writer.writerows(rows)


def build(stage, raw, output):
    manifest = read(output / "source_manifest.json")
    if manifest["download_errors"]:
        raise ValueError("Resolve download failures before building the temporal dataset")
    sources = manifest["sources"]
    for item in sources:
        if sha256(raw / item["file"]) != item["sha256"]:
            raise ValueError(f"Raw archive hash mismatch: {item['file']}")
    days = expected_days()
    living = sorted(str(raw / r["file"]) for r in sources if r["dataset"] == "OA-22657")
    with ProcessPoolExecutor(max_workers=4) as pool:
        observed = {}
        for day, rows in pool.map(living_rows, map(Path, living)):
            observed[day] = rows
            print(f"Checked OD {day}: {len(rows)}", flush=True)
    if len(living) != len(days) or sorted(observed) != days:
        raise ValueError("OD coverage does not match the intended workdays")
    published_rows = [row for day in days for row in observed[day]]
    clipped = [row for row in published_rows if (row[0], row[1]) in MEASUREMENT_ANOMALIES]
    all_rows = [row for row in published_rows if (row[0], row[1]) not in MEASUREMENT_ANOMALIES]
    od_header = ("day", "departure_hour", "direction", "other_administrative_dong",
                 "published_estimated_movements", "status")
    for split in SPLITS:
        rows = [row for row in all_rows if split_for(row[0]) == split]
        write_gzip_csv(output / f"od_{split}.csv.gz", od_header, lambda writer: write_living(rows, writer))
    write_gzip_csv(output / "od_test_clipped_anomaly.csv.gz", od_header,
                   lambda writer: write_living(clipped, writer))
    segment_keys, boarding_keys = traffic_keys(read(stage / "bus.json"))
    supply = {}
    for dataset, name, keys, header in (
        ("OA-21217", "evaluation_bus_section_times", segment_keys,
         ("day", "hour", "route_id", "from_order", "to_order", "from_stop", "to_stop", "published_time")),
        ("OA-21220", "evaluation_bus_run_counts", boarding_keys,
         ("day", "hour", "route_id", "stop_order", "stop_id", "positive_count"))):
        matches = [r for r in sources if r["dataset"] == dataset]
        supply[dataset] = write_gzip_csv(output / f"{name}.csv.gz", header,
                                        lambda writer: traffic_rows(raw, matches, dataset, keys, days, writer))
    missing_supply = [[dataset, day, hour] for dataset, day_counts in supply.items()
                      for day, counts in day_counts.items() for hour, count in counts.items() if not count]
    verification = {"observation_days": days, "holiday_dates_excluded": sorted(HOLIDAYS),
                    "missing_bus_day_hours": missing_supply,
                    "split_days": {split: [day for day in days if split_for(day) == split] for split in SPLITS},
                    "od_rows": {split: sum(split_for(row[0]) == split for row in all_rows) for split in SPLITS},
                    "od_suppressed_pairs": sum(row[4] is None for row in all_rows),
                    "od_clipped_measurement_anomalies": {
                        "day_hours": [[day, hour, reason] for (day, hour), reason in sorted(MEASUREMENT_ANOMALIES.items())],
                        "rows": len(clipped), "file": "od_test_clipped_anomaly.csv.gz",
                        "evidence": "Seoul-wide 07h/08h totals are 0.83/0.85x the mean of 2026-10-26 and 10-28; 02-12h are 0.82-0.88x; 14-19h are 0.97-1.03x.",
                        "use": "main results exclude these rows; sensitivity analysis adds them back"},
                    "bus_coverage": supply,
                    "bus_usage": "existing network evaluation only; excluded from Beam and RL search data",
                    "bus_matching_snapshot": "2026-11-02 route-stop file; unmatched keys omitted",
                    "bus_section_time_units": "published numeric values; seconds interpretation checked separately",
                    "note": "OD are administrative observations and still require a dwelling and grid allocation model."}
    write_json(output / "verification.json", verification)
    print({split: (len(verification["split_days"][split]), verification["od_rows"][split]) for split in SPLITS})
    print(f"Bus day-hour gaps: {len(missing_supply)}")


if __name__ == "__main__":
    base = Path(__file__).parent
    build(base, base / "raw", base / "temporal")
