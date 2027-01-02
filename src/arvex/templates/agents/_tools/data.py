"""Describe and query CSV, TSV, and JSON tables without changing them."""

from collections import Counter
import csv
import json
import math
from pathlib import Path
import sqlite3
from time import monotonic

MAX_FILE = 50_000_000
MAX_ROWS = 200


def number(value):
    if isinstance(value, (int, float)):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        pass
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def load(workspace, path):
    relative = Path(path)
    file = workspace.resolve() / relative
    if relative.is_absolute() or {"..", ".arvex", ".git"} & set(relative.parts) or not file.resolve().is_relative_to(workspace.resolve()):
        raise ValueError("Use a path inside the workspace.")
    if not file.is_file():
        raise ValueError("There is no file at that path.")
    if file.stat().st_size > MAX_FILE:
        raise ValueError("That file is larger than 50 MB.")
    kind = file.suffix.lower()
    if kind == ".json":
        rows = json.loads(file.read_text(encoding="utf-8-sig"))
        if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
            raise ValueError("The JSON file must contain a list of objects.")
        names = list(dict.fromkeys(key for row in rows for key in row))
        rows = [[json.dumps(value) if isinstance(value := row.get(name), (dict, list)) else value for name in names] for row in rows]
    elif kind in (".csv", ".tsv"):
        with file.open(encoding="utf-8-sig", newline="") as stream:
            sample = stream.read(8192)
            stream.seek(0)
            separator = "\t" if kind == ".tsv" else max(",;\t|", key=sample.partition("\n")[0].count)
            reader = csv.reader(stream, delimiter=separator)
            names = next(reader, None)
            rows = [row for row in reader if row]
        if not names:
            raise ValueError("The file has no header row.")
        if any(len(row) > len(names) for row in rows):
            raise ValueError("Some rows have more values than the header. Check the separator and quoting.")
        rows = [[value.strip() or None for value in row] + [None] * (len(names) - len(row)) for row in rows]
    else:
        raise ValueError("Use a .csv, .tsv, or .json file.")
    seen, columns = set(), []
    for position, name in enumerate(names, 1):
        name = name.strip() or f"column_{position}"
        while name.casefold() in seen:  # SQL column names ignore case.
            name += "_2"
        seen.add(name.casefold())
        columns.append(name)
    return columns, rows


def profile_data(*, workspace, path):
    columns, rows = load(workspace, path)
    report = []
    for index, name in enumerate(columns[:60]):
        values = [row[index] for row in rows if row[index] is not None]
        numbers = [parsed for value in values if (parsed := number(value)) is not None]
        entry = {"name": name, "missing": len(rows) - len(values), "distinct": len(set(values))}
        if values and len(numbers) == len(values):
            entry.update(type="number", min=min(numbers), max=max(numbers), mean=round(sum(numbers) / len(numbers), 4))
        else:
            entry.update(type="text", common=[[str(value)[:60], count] for value, count in Counter(values).most_common(5)])
            if numbers:
                entry["numeric_values"] = len(numbers)
        report.append(entry)
    return {"path": path, "rows": len(rows), "columns": report, "columns_omitted": max(0, len(columns) - 60)}


def query_data(*, workspace, path, sql):
    """Run one read-only SQL statement. The file is the table named data."""
    columns, rows = load(workspace, path)
    numeric = [all(row[index] is None or number(row[index]) is not None for row in rows) for index in range(len(columns))]
    names = ", ".join('"' + name.replace('"', '""') + '"' for name in columns)
    db = sqlite3.connect(":memory:")
    try:
        db.execute(f"CREATE TABLE data ({names})")
        db.executemany(f"INSERT INTO data VALUES ({', '.join('?' * len(columns))})",
                       ([number(value) if numeric[index] else value for index, value in enumerate(row)] for row in rows))
        readable = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
        db.set_authorizer(lambda action, *_: sqlite3.SQLITE_OK if action in readable else sqlite3.SQLITE_DENY)
        ends = monotonic() + 20
        db.set_progress_handler(lambda: monotonic() > ends, 100_000)
        cursor = db.execute(sql)
        found = cursor.fetchmany(MAX_ROWS + 1)
        header = [item[0] for item in cursor.description or ()]
    except (sqlite3.Error, sqlite3.Warning) as error:
        raise ValueError(f"The query failed: {error}") from None
    finally:
        db.close()
    return {"columns": header, "rows": found[:MAX_ROWS], "truncated": len(found) > MAX_ROWS}
