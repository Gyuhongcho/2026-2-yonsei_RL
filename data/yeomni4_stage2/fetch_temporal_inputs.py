"""Fetch the public Seoul archives for the eight-week temporal comparison."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path
from os import getpid
import re
import shutil
from time import sleep
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

from build import write_json
from build_experiment import sha256


START = date(2026, 9, 7)
HOLIDAYS = {"20260924", "20260925", "20261005", "20261009"}
CATALOG = "https://data.seoul.go.kr/dataList/{code}/F/1/datasetView.do"
DOWNLOAD = "https://datafile.seoul.go.kr/bigfile/iot/inf/nio_download.do?&useCache=false"
BUS_DATASETS = {
    "OA-21217": "tpss_route_section_speedh",
    "OA-21220": "tpss_sta_route_hturn",
}


def expected_days():
    days = [START + timedelta(days=i) for i in range(56)]
    return [d.strftime("%Y%m%d") for d in days if d.weekday() < 5 and d.strftime("%Y%m%d") not in HOLIDAYS]


def published_catalog(code):
    with urlopen(CATALOG.format(code=code), timeout=30) as response:
        html = response.read().decode("ascii", errors="replace")
    form = re.search(r'<form[^>]+name="frmFile".*?</form>', html, re.S)
    inf_seq = re.search(r'name="infSeq"\s+value="([^"]+)"', form.group()).group(1)
    entries = dict(re.findall(
        r'<span title="([^"]+)" onclick="javascript:downloadFile\(\x27([^\x27]+)\x27\);">', html))
    return inf_seq, entries


def archive_plan(raw):
    extra = raw / "experiment"
    specific = extra / "seoul_temporal"
    living_files = {f"seoul_trans_admdong3_final_{d}.zip":
                    raw / "living.zip" if d == "20261029" else
                    extra / f"living_{d}.zip" if d in {"20261026", "20261027", "20261028", "20261030"} else
                    specific / f"living_{d}.zip" for d in expected_days()}
    yield "OA-22657", living_files
    for code, prefix in BUS_DATASETS.items():
        yield code, {f"{prefix}_{period}.zip": specific / f"{prefix}_{period}.zip" for period in (
            "202609", "2026.09.28-10.04", "2026.10.05-10.11", "2026.10.12-10.18",
            "2026.10.19-10.25", "2026.10.26-11.01")}


def fetch(raw, code, inf_seq, seq, published_name, target):
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(f".{getpid()}.part")
        data = urlencode({"infId": code, "infSeq": inf_seq, "seq": seq, "seqNo": ""}).encode()
        request = Request(DOWNLOAD, data=data, headers={"Referer": "https://data.seoul.go.kr/"})
        for attempt in range(3):
            try:
                with urlopen(request, timeout=65) as response, temporary.open("wb") as stream:
                    signature = response.read(4)
                    if signature != b"PK\x03\x04":
                        raise ValueError(f"Unexpected download content for {published_name}")
                    stream.write(signature)
                    shutil.copyfileobj(response, stream, length=1024 * 1024)
                with ZipFile(temporary) as archive:
                    if not any(name.lower().endswith(".csv") for name in archive.namelist()):
                        raise ValueError(f"Archive contains no CSV: {published_name}")
                temporary.replace(target)
                break
            except (BadZipFile, OSError, ValueError):
                if temporary.exists():
                    temporary.unlink()
                if attempt == 2:
                    raise
                sleep(2 * (attempt + 1))
    with ZipFile(target) as archive:
        members = [name for name in archive.namelist() if name.lower().endswith(".csv")]
        if not members:
            raise ValueError(f"Archive contains no CSV: {target.name}")
        if code == "OA-22657" and Path(published_name).with_suffix(".csv").name not in {
                Path(member).name for member in members}:
            raise ValueError(f"Wrong observation date in {target.name}")
    return {"file": target.relative_to(raw).as_posix(), "catalog": CATALOG.format(code=code),
            "dataset": code, "infSeq": inf_seq, "seq": seq, "published_name": published_name,
            "bytes": target.stat().st_size, "sha256": sha256(target), "csv_members": members}


def main():
    base = Path(__file__).parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=base / "raw")
    parser.add_argument("--output", type=Path, default=base / "temporal")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    records, errors, tasks = [], {}, []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for code, names in archive_plan(args.raw):
            inf_seq, published = published_catalog(code)
            for name, target in names.items():
                tasks.append((pool.submit(fetch, args.raw, code, inf_seq, published[name], name, target), name))
        by_future = dict(tasks)
        for future in as_completed(by_future):
            name = by_future[future]
            try:
                records.append(future.result())
                print(f"{len(records)}/{len(tasks)} {name}", flush=True)
            except Exception as exc:
                errors[name] = str(exc)
                print(f"ERROR {name}: {exc}", flush=True)
    write_json(args.output / "source_manifest.json", {"sources": sorted(records, key=lambda row: row["file"]),
                                                      "download_errors": errors})
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
