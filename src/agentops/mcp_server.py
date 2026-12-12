"""MCP server that exposes the operations database and an allowlisted HTTP API as tools.

SQL access is read-only in two layers: the query must parse as a single SELECT, and
it runs inside a read-only transaction, so a clever query still cannot write.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx
import sqlglot
from mcp.server.mcpserver import MCPServer
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from agentops.config import Settings, get_settings
from agentops.db import init_db, make_engine

MAX_ROWS = 200


class QueryRejectedError(ValueError):
    pass


def check_read_only(sql: str, dialect: str) -> str:
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except sqlglot.errors.ParseError as exc:
        raise QueryRejectedError(f"could not parse SQL: {exc}") from exc
    if len(statements) != 1:
        raise QueryRejectedError("send exactly one statement")
    stmt = statements[0]
    if not isinstance(stmt, sqlglot.exp.Query):
        raise QueryRejectedError(f"only SELECT queries are allowed, got {stmt.key.upper()}")
    banned = (sqlglot.exp.Insert, sqlglot.exp.Update, sqlglot.exp.Delete, sqlglot.exp.Drop, sqlglot.exp.Create)
    if any(stmt.find(node) for node in banned):
        raise QueryRejectedError("query contains a write")
    return stmt.sql(dialect=dialect)


def run_query(engine: Engine, sql: str, limit: int = MAX_ROWS) -> dict[str, Any]:
    dialect = "postgres" if engine.dialect.name == "postgresql" else engine.dialect.name
    safe_sql = check_read_only(sql, dialect)
    with engine.connect() as conn:
        if engine.dialect.name == "postgresql":
            conn.execute(text("SET TRANSACTION READ ONLY"))
        else:
            conn.execute(text("PRAGMA query_only = ON"))
        try:
            result = conn.execute(text(safe_sql))
            rows = result.fetchmany(limit + 1)
            columns = list(result.keys())
        finally:
            if engine.dialect.name != "postgresql":
                conn.execute(text("PRAGMA query_only = OFF"))
            conn.rollback()
    truncated = len(rows) > limit
    return {
        "columns": columns,
        "rows": [[_jsonable(v) for v in row] for row in rows[:limit]],
        "truncated": truncated,
    }


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (int, float, str, bool)):
        return value
    return str(value)


def allowed_url(url: str, allowlist: list[str]) -> bool:
    target = urlparse(url)
    for prefix in allowlist:
        allowed = urlparse(prefix)
        if target.scheme == allowed.scheme and target.netloc == allowed.netloc and target.path.startswith(allowed.path):
            return True
    return False


def build_server(settings: Settings | None = None, engine: Engine | None = None) -> MCPServer:
    settings = settings or get_settings()
    engine = engine or make_engine(settings.database_url)
    init_db(engine)
    server = MCPServer(
        name="agent-ops-data",
        instructions="Read-only access to the operations database and an allowlisted HTTP API.",
    )

    @server.tool(description="List tables in the operations database.")
    def list_tables() -> list[str]:
        return sorted(inspect(engine).get_table_names())

    @server.tool(description="Describe the columns of one table.")
    def describe_table(table: str) -> list[dict[str, str]]:
        insp = inspect(engine)
        if table not in insp.get_table_names():
            raise ValueError(f"unknown table {table}")
        return [{"name": c["name"], "type": str(c["type"])} for c in insp.get_columns(table)]

    @server.tool(description="Run one read-only SELECT query. Returns at most 200 rows.")
    def sql_query(sql: str) -> dict[str, Any]:
        return run_query(engine, sql)

    @server.tool(description="GET a JSON resource from an allowlisted API.")
    def http_get(url: str) -> Any:
        if not allowed_url(url, settings.http_tool_allowlist):
            raise ValueError(f"{url} is not on the allowlist")
        resp = httpx.get(url, timeout=15, follow_redirects=False)
        resp.raise_for_status()
        return resp.json()

    return server


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
