# Changelog

2026-12-12 | README / CI | rewrote README to the v2 layout and hardened CI; demo recorded in CI and published as GIF + MP4, shown at the top of the README.
2026-12-12 | deploy | added Docker, Compose, Postgres-backed tests and Render config.
2026-12-12 | initial build | guardrailed agent-ops platform: LLM provider layer (mock / Ollama / Groq / Gemini), prompt-injection scoring + PII detection, context-graph policy engine with default rules, hash-chained audit log, business tools + span tracing, LangGraph engine with approval interrupts, read-only MCP data server, API + approval console + CLI, eval suite + CI threshold gate, Playwright e2e tests. CI: lint / test / eval-gate / e2e / attribution / secrets.
