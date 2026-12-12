# Architecture

## Run lifecycle

1. **Guard.** The request is scored for prompt injection before any model sees it. Ten weighted
   signals (instruction override, role hijack, prompt leak, fake delimiters, exfiltration, control
   bypass, and so on) run over the raw text, a leetspeak-normalised copy and any base64 blobs it
   contains. Scores combine as independent evidence, `1 - prod(1 - w)`. At 0.6 or above the run
   stops and the audit log records why.
2. **Plan.** The planner turns the request into at most eight tool calls. Later steps can point at
   earlier outputs with `$steps.<i>.<field>`, so the model never has to guess an id or amount it
   has not seen. Plans are validated with Pydantic and unknown tools are rejected.
3. **Work.** The worker runs one step per graph node. Read tools run directly. Write tools first go
   through the context graph:
   - `allow` runs the tool,
   - `deny` records the refusal and moves on,
   - `require_approval` calls LangGraph's `interrupt()`. The run is checkpointed (SQLite) and the
     process can restart. `POST /api/runs/{id}/approval` resumes it with the reviewer's answer.
4. **Review.** A reviewer agent reads the request, plan and results and returns `complete`,
   `incomplete` or `issue` with a summary.

Every node is a span in the tracer (JSONL locally, Langfuse when configured) and every decision is a
line in the audit log.

## Context graph

Business rules are nodes; exceptions are edges pointing at the rule they override. Deciding an
action means: find base rules whose conditions hold, follow matching exceptions down as far as they
go, and pick the strictest outcome across chains. The decision keeps the full path, for example
`refund.window -> refund.window.defect`, so the approval screen can say *why* a person is being
asked.

Rules live in `src/agentops/policies/rules.json`. Cycles and exceptions to unknown rules are rejected
at load time.

## Audit log

Append-only JSONL. Each record holds the SHA-256 of the record before it, so changing, deleting or
reordering any line breaks the chain. `GET /api/audit/verify` and `agentops verify` walk the chain
and report the first bad record.

## MCP server

`agentops-mcp` exposes the operations database to any MCP client:

| Tool | What it does |
| --- | --- |
| `list_tables`, `describe_table` | schema discovery |
| `sql_query` | one read-only `SELECT`, max 200 rows |
| `http_get` | GET from an allowlisted API prefix |

`sql_query` is read-only in two layers. `sqlglot` must parse the input as exactly one query with no
write nodes (this catches `WITH x AS (DELETE ...) SELECT`). The query then runs in a read-only
transaction (`SET TRANSACTION READ ONLY` on Postgres, `PRAGMA query_only` on SQLite), which blocks
side effects such as `nextval()` that a parser cannot see.
