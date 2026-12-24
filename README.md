# Rowdelta

Find what changed between two CSV exports even when someone sorted the rows or rearranged the columns. Python 3.10+ with no external dependencies.

## Try it

Save these as `before.csv` and `after.csv`.

```csv
sku,stock
AX,12
BZ,4
```

```csv
sku,stock
BZ,4
AX,8
```

```sh
python rowdelta.py before.csv after.csv -k sku
python rowdelta.py before.csv after.csv -k sku --json > changes.json
```

The report flags only AX. Stock fell from 12 to 8. For a per-warehouse inventory, use `-k sku -k warehouse` when both columns are present.

## Automation

Pass `--check` for exit code 0 on equality, 1 on differences and 2 on invalid input. Use `python -m unittest -v` to run the suite.

## Large snapshots

Use `--disk` when the inputs or differences may exceed available RAM. Try it with the inventory example above.

```sh
python rowdelta.py before.csv after.csv -k sku --disk --json --check > changes.json
```

The example writes the same JSON and exits with code 1 because AX changed. Disk mode uses Python’s optional `sqlite3` module. It keeps the index and differences in a temporary SQLite database and emits results one item at a time. This can take longer. Allow temporary disk space for keys, row data and differences. Temporary storage may contain original values until SQLite closes the database. Use the default mode if you need to avoid writing that copy.

### Long individual fields

Python’s CSV parser limits the number of characters in a single field, including a quoted field spanning multiple lines. Check the default with `--help`. If an export contains long notes, choose a positive limit large enough for the longest field.

```sh
python rowdelta.py before.csv after.csv -k sku --disk --field-limit 1000000
```

This option applies to both inputs in either mode. Even with `--disk`, each row must fit in memory. Keep the limit appropriate for your data.

## Comparison rules

- Values are exact strings. Leading zeros and spaces matter.
- UTF-8 files can have a BOM. Duplicate or blank keys and malformed rows fail explicitly. CSV parsing errors identify the input file and the physical line where the parser detected the problem. For an unclosed quoted field, check earlier lines too.
- Added and removed columns appear once as schema changes. Cell edits cover shared columns only.
- By default, Rowdelta indexes the first snapshot in memory and reads the second one row at a time. Allow memory for the first snapshot, unique keys and the resulting differences. JSON contains original values, so handle reports like the input files.

Built with OpenAI Codex.
