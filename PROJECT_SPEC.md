# AgentNativeSDK: Converting SaaS Apps into Agent-First Interfaces

- **Model:** Open-Source MIT SDK + Hosted Agent Analytics/RBAC ($149-$499/mo)
- **Thesis Alignment:** #09 Software Built for AI Agents, #12 Agent-First Infrastructure
- **Full Google Doc Spec:** [AgentNativeSDK: Converting SaaS Apps into Agent-First Interfaces](https://docs.google.com/document/d/1NwRxYRgFx4xRXA3KDge1SwrOtxOHBXuA8rXVih7laPw/edit?usp=drivesdk&ouid=110227624285917376281)
- **Portfolio Strategy:** [00 - Startup & Open-Source Cross-Project Strategy](https://docs.google.com/document/d/12Wpg5mMGnjnl2uhMBTOR0QqRzQj8kwfzTLpvLoRuB5Q/edit?usp=drivesdk&ouid=110227624285917376281)

## 1. Goal & Problem
Give any SaaS app a 10-minute drop-in SDK generating /llms.txt, MCP schemas, dry-run previews, idempotency, and compensating rollbacks.

## 2. Target Customer (ICP) & Monetization
B2B SaaS engineering teams (CRMs, ERPs, ticketing, dev tools) whose enterprise buyers want reliable AI agent compatibility.

## 3. Tech Stack
Python 3.12 (FastAPI/Pydantic v2), TypeScript (Zod/Next.js), MCP/OpenAPI 3.1, SQLite/Redis idempotency store.

## 4. Evaluation & Acceptance Thresholds
>= 95% agent task completion vs. raw REST/browser baseline; >= 50% fewer tokens/retries; 100% rollback state restoration.

## 5. Key Architectural Decision (ADR-001)
Return structured self-correcting error hints + mandatory X-Dry-Run previews rather than opaque HTTP 400s.

## 6. Day 1–5 Quickstart
- [x] Set up python/, typescript/, and examples/demo-crm/ directories
- [x] Implement @agent_action decorator for FastAPI generating /llms.txt and /mcp/tools.json
- [x] Add X-Dry-Run and Idempotency-Key middleware with compensating rollback hooks
- [x] Verify an agent completes 10 CRM tasks and rollback() restores exact initial DB state
