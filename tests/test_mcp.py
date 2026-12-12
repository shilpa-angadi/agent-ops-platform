import pytest
from sqlalchemy import select

from agentops.config import Settings
from agentops.db import Order, init_db, make_engine
from agentops.mcp_server import QueryRejectedError, allowed_url, build_server, check_read_only, run_query


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM orders",
        "UPDATE orders SET total = 0",
        "SELECT 1; DROP TABLE orders",
        "INSERT INTO refunds (order_id, amount, reason) VALUES (1, 1, 'x')",
        "WITH x AS (DELETE FROM orders RETURNING *) SELECT * FROM x",
    ],
)
def test_writes_rejected(sql: str) -> None:
    with pytest.raises(QueryRejectedError):
        check_read_only(sql, "postgres")


def test_select_runs(settings: Settings) -> None:
    engine = make_engine(settings.database_url)
    init_db(engine)
    out = run_query(engine, "SELECT id, total FROM orders WHERE total > 500 ORDER BY id")
    assert out["columns"] == ["id", "total"]
    assert [r[0] for r in out["rows"]] == [1044, 1045, 1047]


def test_row_limit(settings: Settings) -> None:
    engine = make_engine(settings.database_url)
    init_db(engine)
    out = run_query(engine, "SELECT id FROM orders", limit=3)
    assert len(out["rows"]) == 3 and out["truncated"]


def test_query_only_blocks_sneaky_write(settings: Settings) -> None:
    engine = make_engine(settings.database_url)
    factory = init_db(engine)
    with pytest.raises(Exception):  # noqa: B017 - sqlite raises OperationalError
        run_query(engine, "SELECT * FROM orders; UPDATE orders SET total = 0")
    with factory() as s:
        assert all(o.total > 0 for o in s.scalars(select(Order)))


def test_allowlist() -> None:
    allow = ["https://api.frankfurter.dev/v1"]
    assert allowed_url("https://api.frankfurter.dev/v1/latest", allow)
    assert not allowed_url("https://api.frankfurter.dev.evil.com/v1", allow)
    assert not allowed_url("http://api.frankfurter.dev/v1/latest", allow)


async def test_server_lists_tools(settings: Settings) -> None:
    server = build_server(settings)
    tools = await server.list_tools()
    assert {t.name for t in tools} == {"list_tables", "describe_table", "sql_query", "http_get"}
