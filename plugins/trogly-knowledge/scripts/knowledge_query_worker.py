#!/usr/bin/env python3
"""Runs one read-only SQL query on knowledge.db in a process of its own, so the caller can kill it at the time cap.

`knowledge_db.query` starts it as `python -I knowledge_query_worker.py` with pipes for stdin and stdout (never the
MCP server's own). The request comes in on stdin as JSON, {"db", "sql", "limit", "timeout"}; the answer goes out on
stdout as JSON, {"answer": {...}} or {"error": "..."}. It is stdlib only and imports nothing from its own folder, so it
runs under -I: no script folder on sys.path, no PYTHON* variables, no user site-packages.

Every guard runs in here: the file opened read-only (`mode=ro`), `PRAGMA query_only`, an authorizer that allows only
reading, a one-statement check, limits on value size, result columns and LIKE pattern length, a row cap, an answer-size
cap counted the way the answer is sent, and a soft time cap through the progress handler that stops the query with a
readable message just before the caller's hard kill. Extension loading is never enabled. `knowledge_db` imports the
guards from here as well.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from json.encoder import encode_basestring
from pathlib import Path
from typing import Any

DEFAULT_LIMIT = 200
MAX_LIMIT = 1000
MAX_SQL_LENGTH = 20000
# The soft time cap is checked every PROGRESS_STEPS virtual machine steps. One step can still run long (a string
# function on values near MAX_VALUE_BYTES); the caller's hard kill covers that.
PROGRESS_STEPS = 100
# Largest single value a query may make or read (SQLITE_LIMIT_LENGTH). The build refuses to write a bigger one, so
# every stored value stays readable.
MAX_VALUE_BYTES = 1_000_000
# Most result columns a query may return (SQLITE_LIMIT_COLUMN; the widest table has 21). With MAX_VALUE_BYTES this
# bounds the memory one row takes before the answer cap sees it.
MAX_COLUMNS = 100
# Longest LIKE or GLOB pattern (SQLITE_LIMIT_LIKE_PATTERN_LENGTH); long patterns on long values match slowly.
MAX_LIKE_PATTERN_BYTES = 500
# The most answer one query carries, counted as JSON the way the MCP server sends it: each value JSON-encoded (control
# characters become \u0001, six bytes), plus the indentation and separators around each cell and row. Claude Code cuts
# an MCP answer off at 25,000 tokens by default (MAX_MCP_OUTPUT_TOKENS). Measured on real exports, this JSON runs about
# 2.1-2.2 bytes per token, so 36 KB is about 17,000 tokens; random hex, the densest measured (1.55), is about 23,000.
# Real data stays under the limit and the model sees `truncated_reason` instead of an answer cut off mid-row; text
# built to tokenize worse than hex can still pass it.
MAX_RESPONSE_BYTES = 36_000
CELL_OVERHEAD_BYTES = 8
ROW_OVERHEAD_BYTES = 12
SMALL_BLOB_BYTES = 32

# Authorizer actions a read needs: plain SELECT, reading a column, calling a function, and a recursive CTE.
ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
DENIED_FUNCTIONS = {"load_extension"}
# Statements that only read; any other first keyword is named in the refusal.
READ_KEYWORDS = {"SELECT", "WITH", "VALUES"}

# Authorizer action codes by name (sqlite3.h). Listed by hand: sqlite3's other SQLITE_* constants (result codes,
# limits) reuse the same numbers.
_ACTION_NAMES = {
    1: "CREATE INDEX", 2: "CREATE TABLE", 3: "CREATE TEMP INDEX", 4: "CREATE TEMP TABLE", 5: "CREATE TEMP TRIGGER",
    6: "CREATE TEMP VIEW", 7: "CREATE TRIGGER", 8: "CREATE VIEW", 9: "DELETE", 10: "DROP INDEX", 11: "DROP TABLE",
    12: "DROP TEMP INDEX", 13: "DROP TEMP TABLE", 14: "DROP TEMP TRIGGER", 15: "DROP TEMP VIEW", 16: "DROP TRIGGER",
    17: "DROP VIEW", 18: "INSERT", 19: "PRAGMA", 20: "READ", 21: "SELECT", 22: "TRANSACTION", 23: "UPDATE",
    24: "ATTACH", 25: "DETACH", 26: "ALTER TABLE", 27: "REINDEX", 28: "ANALYZE", 29: "CREATE VTABLE",
    30: "DROP VTABLE", 31: "FUNCTION", 32: "SAVEPOINT", 33: "RECURSIVE",
}


class QueryError(Exception):
    """A query refused or stopped, with a message for the model."""


class _Guard:
    """Authorizer and progress handler state for one query. The soft time cap counts from when the guard is made,
    just before the statement runs."""

    def __init__(self, timeout_seconds: float):
        self.deadline = time.monotonic() + timeout_seconds
        self.denied: str | None = None
        self.timed_out = False

    def authorize(self, action: int, arg1: str | None, arg2: str | None, _database: str | None,
                  _trigger: str | None) -> int:
        if action in ALLOWED_ACTIONS and not (action == sqlite3.SQLITE_FUNCTION and
                                              (arg2 or "").lower() in DENIED_FUNCTIONS):
            return sqlite3.SQLITE_OK
        if self.denied is None:
            self.denied = _ACTION_NAMES.get(action, f"action {action}") + (
                f" {arg2}" if action == sqlite3.SQLITE_FUNCTION and arg2 else "")
        return sqlite3.SQLITE_DENY

    def progress(self) -> int:
        if time.monotonic() > self.deadline:
            self.timed_out = True
            return 1
        return 0


def readonly_uri(db_path: Path | str) -> str:
    return f"{Path(db_path).resolve().as_uri()}?mode=ro"


def connect(db_path: Path | str, guard: _Guard) -> sqlite3.Connection:
    """A connection with every database-level guard: read-only file, query_only, the size, column and LIKE pattern
    limits, the read-only authorizer and the soft time cap. Extension loading is never enabled on it."""
    connection = sqlite3.connect(readonly_uri(db_path), uri=True, check_same_thread=False)
    connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)
    connection.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, MAX_COLUMNS)
    connection.setlimit(sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH, MAX_LIKE_PATTERN_BYTES)
    connection.execute("PRAGMA query_only = ON")
    connection.set_authorizer(guard.authorize)
    connection.set_progress_handler(guard.progress, PROGRESS_STEPS)
    return connection


def _skip_blanks(text: str, index: int = 0, semicolons: bool = False) -> int:
    """The index of the first character at or after index that is not whitespace or an SQL comment (-- to the line
    end, /* ... */), nor a semicolon when semicolons is set."""
    while index < len(text):
        if text[index] in " \t\r\n\f" or (semicolons and text[index] == ";"):
            index += 1
        elif text.startswith("--", index):
            end = text.find("\n", index)
            index = len(text) if end < 0 else end + 1
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            index = len(text) if end < 0 else end + 2
        else:
            break
    return index


def _only_comments(text: str) -> bool:
    """Whether text holds nothing but whitespace, semicolons and SQL comments."""
    return _skip_blanks(text, semicolons=True) == len(text)


def first_keyword(statement: str) -> str:
    """The statement's first word in capitals (VACUUM, SELECT, ...), or '' when it doesn't start with a word."""
    start = end = _skip_blanks(statement)
    while end < len(statement) and statement[end].isascii() and statement[end].isalpha():
        end += 1
    return statement[start:end].upper()


def check_sql(sql: Any) -> str:
    """The one statement in sql, without a trailing semicolon; refuses anything that is not exactly one statement."""
    if not isinstance(sql, str):
        raise QueryError("The query must be SQL text.")
    if len(sql) > MAX_SQL_LENGTH:
        raise QueryError(f"The query is longer than {MAX_SQL_LENGTH} characters.")
    text = sql.strip()
    if not text:
        raise QueryError("The query is empty.")
    statement = text
    for index, character in enumerate(text):
        if character == ";" and sqlite3.complete_statement(text[:index + 1]):
            if not _only_comments(text[index + 1:]):
                raise QueryError("Send exactly one SQL statement per query (found more after a ';').")
            statement = text[:index]
            break
    if _only_comments(statement):
        raise QueryError("The query has no SQL statement, only comments or semicolons.")
    return statement


def check_limit(limit: Any) -> int:
    """limit as a row count from 1 to MAX_LIMIT; only a real whole number (not a bool or a float) is taken."""
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise QueryError(f"limit must be a whole number from 1 to {MAX_LIMIT}, not {limit!r}.")
    return max(1, min(MAX_LIMIT, limit))


def _cell(value: Any) -> Any:
    """A JSON-safe cell: blobs become hex (small ones) or a size note."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        data = bytes(value)
        return f"x'{data.hex()}'" if len(data) <= SMALL_BLOB_BYTES else f"<blob {len(data)} bytes>"
    return value


def _json_size(cell: Any) -> int:
    """Bytes the cell takes as JSON with non-ASCII left as UTF-8, the way the MCP server encodes it."""
    if isinstance(cell, str):
        return len(encode_basestring(cell).encode("utf-8", "surrogatepass"))
    if cell is None:
        return 4
    if isinstance(cell, float):
        return len(json.dumps(cell))
    return len(str(cell))


def _cell_size(value: Any, cell: Any) -> int:
    """What one value costs the answer cap: its JSON size, and for a blob at least its real bytes (not the shorter
    size note it becomes)."""
    size = _json_size(cell)
    if isinstance(value, (bytes, bytearray, memoryview)):
        size = max(size, len(value))
    return size + CELL_OVERHEAD_BYTES


def refusal(statement: str, guard: _Guard, error: sqlite3.Error) -> str:
    """Why the authorizer refused: the statement the user sent when it isn't a read, else the refused action."""
    keyword = first_keyword(statement)
    if keyword and keyword not in READ_KEYWORDS:
        return f"Only reading is allowed: {keyword} is not permitted ({error})."
    if guard.denied:
        return f"Only reading is allowed: {guard.denied} is not permitted ({error})."
    return f"Only SELECT queries are allowed ({error})."


def run_query(db_path: Path | str, sql: Any, limit: Any, timeout_seconds: float) -> dict[str, Any]:
    """Run one read-only statement and return {columns, rows, row_count, truncated[, truncated_reason]}."""
    statement = check_sql(sql)
    limit = check_limit(limit)
    guard = _Guard(timeout_seconds)
    connection = connect(db_path, guard)
    rows: list[list[Any]] = []
    truncated_reason = None
    try:
        cursor = connection.execute(statement)
        columns = [description[0] for description in cursor.description or []]
        size = sum(_json_size(column) + CELL_OVERHEAD_BYTES for column in columns)
        if size > MAX_RESPONSE_BYTES:
            raise QueryError(f"The column names alone pass the {MAX_RESPONSE_BYTES // 1000} KB answer cap; name the "
                             "columns shorter with AS.")
        for row in cursor:
            if len(rows) == limit:
                truncated_reason = f"more than {limit} rows matched (limit)"
                break
            cells = [_cell(value) for value in row]
            size += ROW_OVERHEAD_BYTES + sum(_cell_size(value, cell) for value, cell in zip(row, cells))
            if size > MAX_RESPONSE_BYTES:
                truncated_reason = (f"the answer reached the {MAX_RESPONSE_BYTES // 1000} KB size cap after "
                                    f"{len(rows)} rows; narrow the query: fewer or shorter columns, a WHERE that "
                                    "matches fewer rows, or a smaller LIMIT")
                break
            rows.append(cells)
    except sqlite3.Error as error:
        if guard.timed_out:
            raise QueryError(f"The query ran longer than {timeout_seconds:g} seconds and was stopped; narrow it "
                             "down (WHERE, LIMIT) or avoid runaway recursion.") from error
        if guard.denied or "not authorized" in str(error) or "authorization denied" in str(error):
            raise QueryError(refusal(statement, guard, error)) from error
        if isinstance(error, sqlite3.DataError) or "too big" in str(error):
            raise QueryError(f"SQLite: {error} (a single value may be at most {MAX_VALUE_BYTES} bytes).") from error
        if "too many columns" in str(error):
            raise QueryError(f"SQLite: {error} (a query may return at most {MAX_COLUMNS} columns).") from error
        if "pattern too complex" in str(error):
            raise QueryError(f"SQLite: {error} (a LIKE or GLOB pattern may be at most {MAX_LIKE_PATTERN_BYTES} "
                             "bytes).") from error
        raise QueryError(f"SQLite: {error}") from error
    finally:
        connection.close()
    answer: dict[str, Any] = {"columns": columns, "rows": rows, "row_count": len(rows),
                              "truncated": truncated_reason is not None}
    if truncated_reason:
        answer["truncated_reason"] = truncated_reason
    return answer


def main() -> int:
    """Read one request from stdin, write one answer to stdout. Every failure becomes an {"error"} answer."""
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        response: dict[str, Any] = {"answer": run_query(request["db"], request["sql"], request["limit"],
                                                        float(request["timeout"]))}
    except QueryError as error:
        response = {"error": str(error)}
    except Exception as error:  # noqa: BLE001 - the caller gets the reason instead of a bare exit code
        response = {"error": f"The query failed: {type(error).__name__}: {error}"}
    sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False).encode("utf-8", "surrogatepass"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
