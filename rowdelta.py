"""Compare CSV snapshots by stable keys, ignoring row and column order."""
import argparse
import csv
import json
import sys
from contextlib import contextmanager
from pathlib import Path


def records(stream, path):
    reader = csv.reader(stream, strict=True)
    try:
        for values in reader:
            yield reader.line_num, values
    except csv.Error as exc:
        raise csv.Error(f"{path} line {reader.line_num}: {exc}") from exc


def keyed_rows(reader, fields, keys, path):
    seen = set()
    for line, values in reader:
        if not values:
            continue
        if len(values) != len(fields):
            raise ValueError(f"{path} line {line} has the wrong field count")
        row = dict(zip(fields, values))
        key = tuple(row[k] for k in keys)
        if key in seen or any(not x.strip() for x in key):
            raise ValueError(f"{path} line {line} has a duplicate or blank key")
        seen.add(key)
        yield key, row


@contextmanager
def open_table(path, keys):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = records(stream, path)
        _, fields = next(reader, (0, []))
        if len(set(fields)) != len(fields) or any(not f.strip() for f in fields):
            raise ValueError(f"{path} has duplicate or blank headers")
        missing = set(keys) - set(fields)
        if missing:
            raise ValueError(f"{path} missing keys {sorted(missing)}")
        yield set(fields), keyed_rows(reader, fields, keys, path)


def read_table(path, keys):
    with open_table(path, keys) as (fields, rows):
        return fields, dict(rows)


def compare(old, new, keys):
    if not keys or len(set(keys)) != len(keys):
        raise ValueError("Supply one or more distinct key columns")
    a, before = read_table(old, keys)
    added, changes = {}, {}
    with open_table(new, keys) as (b, rows):
        common = sorted((a & b) - set(keys))
        for ident, right in rows:
            # Release each match as we go. Remaining old rows are deletions.
            left = before.pop(ident, None)
            if left is None:
                added[ident] = right
                continue
            edits = {k: {"from": left[k], "to": right[k]}
                     for k in common if left[k] != right[k]}
            if edits:
                changes[ident] = {"key": dict(zip(keys, ident)), "fields": edits}
    return {
        "new_columns": sorted(b - a),
        "lost_columns": sorted(a - b),
        "added": [added[k] for k in sorted(added)],
        "removed": [before[k] for k in sorted(before)],
        "changed": [changes[k] for k in sorted(changes)],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old")
    parser.add_argument("new")
    parser.add_argument("-k", "--key", action="append", required=True,
                        help="Repeat for composite identifiers")
    parser.add_argument("--json", action="store_true", help="Print full details")
    parser.add_argument("--check", action="store_true", help="Exit 1 on differences")
    args = parser.parse_args()
    try:
        report = compare(args.old, args.new, args.key)
    except (ValueError, OSError, csv.Error) as exc:
        parser.error(str(exc))
    if args.json:
        json.dump(report, sys.stdout, indent=2, sort_keys=True)
        print()
    else:
        for category, values in report.items():
            print(f"{category:>12}  {len(values)}")
        for item in report["changed"]:
            print(json.dumps(item["key"]), "→", json.dumps(sorted(item["fields"])))
    return int(args.check and any(report.values()))


if __name__ == "__main__":
    sys.exit(main())
