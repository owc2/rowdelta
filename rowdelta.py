"""Compare CSV snapshots by stable keys, ignoring row and column order."""
import argparse
import csv
import json
import sys
from contextlib import closing, contextmanager
from pathlib import Path


def records(stream, path):
    reader = csv.reader(stream, strict=True)
    try:
        for values in reader:
            yield reader.line_num, values
    except csv.Error as exc:
        hint = " (raise --field-limit for larger fields)" if "field larger than field limit" in str(exc) else ""
        raise csv.Error(f"{path} line {reader.line_num}: {exc}{hint}") from exc


def keyed_rows(reader, fields, keys, path):
    for line, values in reader:
        if not values:
            continue
        if len(values) != len(fields):
            raise ValueError(f"{path} line {line} has the wrong field count")
        row = dict(zip(fields, values))
        key = tuple(row[k] for k in keys)
        if any(not x.strip() for x in key):
            raise ValueError(f"{path} line {line} has a duplicate or blank key")
        yield line, key, row


def unique_rows(rows, path):
    seen = set()
    for line, key, row in rows:
        if key in seen:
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
        return fields, dict(unique_rows(rows, path))


def cell_changes(keys, ident, common, left, right):
    edits = {k: {"from": left[k], "to": right[k]}
             for k in common if left[k] != right[k]}
    if edits:
        return {"key": dict(zip(keys, ident)), "fields": edits}
    return None


def validate_keys(keys):
    if not keys or len(set(keys)) != len(keys):
        raise ValueError("Supply one or more distinct key columns")


def compare(old, new, keys):
    validate_keys(keys)
    a, before = read_table(old, keys)
    added, changes = {}, {}
    with open_table(new, keys) as (b, rows):
        common = sorted((a & b) - set(keys))
        for ident, right in unique_rows(rows, new):
            # Release each match as we go. Remaining old rows are deletions.
            left = before.pop(ident, None)
            if left is None:
                added[ident] = right
                continue
            change = cell_changes(keys, ident, common, left, right)
            if change:
                changes[ident] = change
    return {
        "new_columns": sorted(b - a),
        "lost_columns": sorted(a - b),
        "added": [added[k] for k in sorted(added)],
        "removed": [before[k] for k in sorted(before)],
        "changed": [changes[k] for k in sorted(changes)],
    }


def disk_key(ident):
    # Hex preserves UTF-8 byte order. The separator sorts before every hex
    # digit, so prefix keys and embedded control characters sort like tuples.
    return "!".join(part.encode("utf-8").hex() for part in ident)


def disk_compare(db, old, new, keys):
    import sqlite3

    validate_keys(keys)
    db.execute("CREATE TABLE diff (id TEXT PRIMARY KEY, kind TEXT, payload TEXT) WITHOUT ROWID")
    with open_table(old, keys) as (a, rows):
        for line, ident, row in rows:
            try:
                db.execute("INSERT INTO diff VALUES (?, 'removed', ?)",
                           (disk_key(ident), json.dumps(row)))
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"{old} line {line} has a duplicate or blank key") from exc

    with open_table(new, keys) as (b, rows):
        common = sorted((a & b) - set(keys))
        for line, ident, right in rows:
            key = disk_key(ident)
            match = db.execute("SELECT kind, payload FROM diff WHERE id=?", (key,)).fetchone()
            if match is None:
                db.execute("INSERT INTO diff VALUES (?, 'added', ?)", (key, json.dumps(right)))
                continue
            # Even unchanged matches keep their key to catch later duplicates.
            if match[0] != "removed":
                raise ValueError(f"{new} line {line} has a duplicate or blank key")
            change = cell_changes(keys, ident, common, json.loads(match[1]), right)
            db.execute("UPDATE diff SET kind=?, payload=? WHERE id=?",
                       ("changed" if change else "equal", json.dumps(change) if change else None, key))

    def items(kind):
        for (payload,) in db.execute("SELECT payload FROM diff WHERE kind=? ORDER BY id", (kind,)):
            yield json.loads(payload)

    report = {"new_columns": sorted(b - a), "lost_columns": sorted(a - b)}
    counts = {name: len(values) for name, values in report.items()}
    for kind in ("added", "removed", "changed"):
        report[kind] = items(kind)
        counts[kind] = db.execute("SELECT count(*) FROM diff WHERE kind=?", (kind,)).fetchone()[0]
    return report, counts


def write_disk_json(report):
    # Match the default pretty printer while retaining only one item at a time.
    print("{")
    for index, name in enumerate(sorted(report)):
        if index:
            print(",")
        print("  " + json.dumps(name) + ": [", end="")
        first = True
        for item in report[name]:
            print("" if first else ",")
            first = False
            encoded = json.dumps(item, indent=2, sort_keys=True)
            print("    " + encoded.replace("\n", "\n    "), end="")
        print("]" if first else "\n  ]", end="")
    print("\n}")


def write_summary(report, counts):
    for category, count in counts.items():
        print(f"{category:>12}  {count}")
    for item in report["changed"]:
        print(json.dumps(item["key"]), "→", json.dumps(sorted(item["fields"])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old")
    parser.add_argument("new")
    parser.add_argument("-k", "--key", action="append", required=True,
                        help="Repeat for composite identifiers")
    parser.add_argument("--json", action="store_true", help="Print full details")
    parser.add_argument("--check", action="store_true", help="Exit 1 on differences")
    parser.add_argument("--disk", action="store_true", help="Use a temporary SQLite file for large inputs")
    parser.add_argument("--field-limit", type=int, metavar="CHARS",
                        help=f"Maximum characters per CSV field (default {csv.field_size_limit()})")
    args = parser.parse_args()
    if args.field_limit is None:
        return run(args, parser)
    if args.field_limit < 1:
        parser.error("--field-limit must be positive")
    try:
        previous = csv.field_size_limit(args.field_limit)
    except OverflowError:
        parser.error("--field-limit is too large for this platform")
    try:
        return run(args, parser)
    finally:
        csv.field_size_limit(previous)


def run(args, parser):
    if args.disk:
        try:
            import sqlite3
        except ImportError:
            parser.error("--disk requires Python's sqlite3 module")
        try:
            with closing(sqlite3.connect("")) as db:
                report, counts = disk_compare(db, args.old, args.new, args.key)
                if args.json:
                    write_disk_json(report)
                else:
                    write_summary(report, counts)
                return int(args.check and any(counts.values()))
        except (ValueError, OSError, csv.Error, sqlite3.Error) as exc:
            parser.error(str(exc))
    try:
        report = compare(args.old, args.new, args.key)
    except (ValueError, OSError, csv.Error) as exc:
        parser.error(str(exc))
    if args.json:
        json.dump(report, sys.stdout, indent=2, sort_keys=True)
        print()
    else:
        write_summary(report, {name: len(values) for name, values in report.items()})
    return int(args.check and any(report.values()))


if __name__ == "__main__":
    sys.exit(main())
