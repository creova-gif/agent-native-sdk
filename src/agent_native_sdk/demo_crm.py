from __future__ import annotations

import re
import sqlite3
import threading
from typing import Any, Literal

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field

from agent_native_sdk import (
    AgentActionError,
    AgentNativeSDK,
    FieldErrorHint,
    agent_action,
)

_SQL_IDENT_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def _validate_sql_identifier(identifier: str) -> str:
    if not _SQL_IDENT_RE.match(identifier):
        raise ValueError(f"Invalid SQL identifier: {identifier!r}")
    return identifier


ContactTier = Literal["free", "pro", "enterprise"]
ContactStatus = Literal["lead", "active", "archived"]
DealStage = Literal["prospecting", "qualified", "proposal", "negotiation", "closed_won", "closed_lost"]
TaskPriority = Literal["low", "medium", "high", "urgent"]
NoteVisibility = Literal["internal", "customer_facing"]


class ContactCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contact_id: str = Field(..., min_length=2, description="Unique contact identifier (e.g. c_104)")
    name: str = Field(..., min_length=2, description="Full name of the contact")
    email: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", description="Work email address")
    company: str = Field(..., min_length=2, description="Company or organization name")
    tier: ContactTier = Field(..., description="Subscription tier: free, pro, or enterprise")
    status: ContactStatus = Field(default="lead", description="Lifecycle status: lead, active, archived")


class ContactTierUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tier: ContactTier = Field(..., description="Target tier: free, pro, or enterprise")
    status: ContactStatus | None = Field(default=None, description="Optional updated lifecycle status")


class ContactRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contact_id: str
    name: str
    email: str
    company: str
    tier: ContactTier
    status: ContactStatus


class DealCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deal_id: str = Field(..., min_length=2, description="Unique deal ID (e.g. d_203)")
    contact_id: str = Field(..., min_length=2, description="Associated contact_id")
    title: str = Field(..., min_length=3, description="Opportunity title")
    amount: float = Field(..., gt=0, le=10_000_000, description="Annual contract value in USD (> 0)")
    stage: DealStage = Field(
        default="prospecting",
        description="Pipeline stage: prospecting, qualified, proposal, negotiation, closed_won, closed_lost",
    )
    discount_pct: float = Field(default=0.0, ge=0.0, le=50.0, description="Discount percentage (0 to 50)")


class DealStageUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: DealStage = Field(..., description="New pipeline stage")


class DealDiscountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    discount_pct: float = Field(
        ...,
        ge=0.0,
        le=50.0,
        description="Approved discount percentage between 0.0 and 50.0",
    )


class DealRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deal_id: str
    contact_id: str
    title: str
    amount: float
    stage: DealStage
    discount_pct: float


class TaskCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(..., min_length=2, description="Unique task identifier (e.g. t_301)")
    deal_id: str = Field(..., min_length=2, description="Associated deal_id")
    assignee: str = Field(..., min_length=2, description="Owner username or email")
    title: str = Field(..., min_length=3, description="Action item summary")
    priority: TaskPriority = Field(..., description="Priority level: low, medium, high, urgent")


class TaskRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    deal_id: str
    assignee: str
    title: str
    priority: TaskPriority
    completed: bool


class NoteCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note_id: str = Field(..., min_length=2, description="Unique note identifier (e.g. n_401)")
    contact_id: str = Field(..., min_length=2, description="Target contact_id")
    body: str = Field(..., min_length=5, description="Note content")
    visibility: NoteVisibility = Field(default="internal", description="Visibility scope: internal or customer_facing")


class NoteRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note_id: str
    contact_id: str
    body: str
    visibility: NoteVisibility


class ArchiveContactRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=3, description="Audit reason for archiving the contact")
    reassign_open_deals_to: str | None = Field(
        default=None,
        description="Required if the contact owns open deals: target contact_id to inherit open deals",
    )


class CRMDatabase:
    def __init__(self, db_path: str = ":memory:") -> None:
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self.seed_defaults()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS contacts (
                    contact_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    email TEXT UNIQUE NOT NULL,
                    company TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS deals (
                    deal_id TEXT PRIMARY KEY,
                    contact_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    amount REAL NOT NULL,
                    stage TEXT NOT NULL,
                    discount_pct REAL NOT NULL DEFAULT 0.0
                );
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    deal_id TEXT NOT NULL,
                    assignee TEXT NOT NULL,
                    title TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    completed INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS notes (
                    note_id TEXT PRIMARY KEY,
                    contact_id TEXT NOT NULL,
                    body TEXT NOT NULL,
                    visibility TEXT NOT NULL
                );
                """
            )

    def seed_defaults(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                DELETE FROM notes;
                DELETE FROM tasks;
                DELETE FROM deals;
                DELETE FROM contacts;
                """
            )
            contacts = [
                ("c_101", "Alice Rivera", "alice@acme.io", "Acme Corp", "enterprise", "active"),
                ("c_102", "Bob Chen", "bob@globex.io", "Globex Inc", "pro", "lead"),
                ("c_103", "Carol Dan", "carol@initech.io", "Initech", "free", "active"),
            ]
            self._conn.executemany(
                "INSERT INTO contacts (contact_id, name, email, company, tier, status) VALUES (?, ?, ?, ?, ?, ?)",
                contacts,
            )
            deals = [
                ("d_201", "c_101", "Acme Enterprise Expansion", 120000.0, "negotiation", 5.0),
                ("d_202", "c_102", "Globex Team Rollout", 24000.0, "qualified", 0.0),
            ]
            self._conn.executemany(
                "INSERT INTO deals (deal_id, contact_id, title, amount, stage, discount_pct) VALUES (?, ?, ?, ?, ?, ?)",
                deals,
            )
            tasks = [
                ("t_300", "d_201", "ae_sarah", "Send security review packet", "high", 0),
            ]
            self._conn.executemany(
                "INSERT INTO tasks (task_id, deal_id, assignee, title, priority, completed) VALUES (?, ?, ?, ?, ?, ?)",
                tasks,
            )
            notes = [
                ("n_400", "c_101", "Confirmed SOC2 Type II requirement with CISO.", "internal"),
            ]
            self._conn.executemany(
                "INSERT INTO notes (note_id, contact_id, body, visibility) VALUES (?, ?, ?, ?)",
                notes,
            )

    def dump_state(self) -> dict[str, list[dict[str, Any]]]:
        with self._lock:
            contacts = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT contact_id, name, email, company, tier, status FROM contacts ORDER BY contact_id"
                ).fetchall()
            ]
            deals = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT deal_id, contact_id, title, amount, stage, discount_pct FROM deals ORDER BY deal_id"
                ).fetchall()
            ]
            tasks = [
                {**dict(r), "completed": bool(r["completed"])}
                for r in self._conn.execute(
                    "SELECT task_id, deal_id, assignee, title, priority, completed FROM tasks ORDER BY task_id"
                ).fetchall()
            ]
            notes = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT note_id, contact_id, body, visibility FROM notes ORDER BY note_id"
                ).fetchall()
            ]
            return {
                "contacts": contacts,
                "deals": deals,
                "tasks": tasks,
                "notes": notes,
            }

    def restore_table_row(self, table: str, pk_col: str, pk_val: str, row_data: dict[str, Any] | None) -> None:
        _validate_sql_identifier(table)
        _validate_sql_identifier(pk_col)
        with self._lock, self._conn:
            if row_data is None:
                self._conn.execute(f"DELETE FROM {table} WHERE {pk_col} = ?", (pk_val,))
                return
            if not row_data:
                raise ValueError("row_data cannot be empty")
            cols = [_validate_sql_identifier(c) for c in row_data]
            placeholders = ", ".join(["?"] * len(cols))
            col_list = ", ".join(cols)
            update_clause = ", ".join(f"{c} = excluded.{c}" for c in cols if c != pk_col)
            vals = [int(row_data[c]) if isinstance(row_data[c], bool) else row_data[c] for c in cols]
            if update_clause:
                sql = (
                    f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) "
                    f"ON CONFLICT({pk_col}) DO UPDATE SET {update_clause}"
                )
            else:
                sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) ON CONFLICT({pk_col}) DO NOTHING"
            self._conn.execute(sql, vals)

    def get_row(self, table: str, pk_col: str, pk_val: str) -> dict[str, Any] | None:
        _validate_sql_identifier(table)
        _validate_sql_identifier(pk_col)
        with self._lock:
            row = self._conn.execute(f"SELECT * FROM {table} WHERE {pk_col} = ?", (pk_val,)).fetchone()
            return dict(row) if row is not None else None


def create_crm_app(
    db: CRMDatabase | None = None,
    sdk_db_path: str = ":memory:",
    *,
    enable_global_rollback: bool = False,
    base_url: str = "http://localhost:8000",
    max_body_bytes: int = 1_048_576,
    api_keys: dict[str, str] | None = None,
    rate_limit_rps: float | None = None,
    rate_limit_burst: int | None = None,
) -> tuple[FastAPI, AgentNativeSDK, CRMDatabase]:
    crm_db = db if db is not None else CRMDatabase()
    app = FastAPI(title="Demo B2B CRM", version="1.0.0")
    sdk = AgentNativeSDK(
        app_name="AcmeCRM Agent-Native API",
        app_version="1.0.0",
        base_url=base_url,
        description="B2B CRM supporting contacts, deals, tasks, and notes with full dry-run previews and compensating rollbacks.",
        db_path=sdk_db_path,
        enable_global_rollback=enable_global_rollback,
        max_body_bytes=max_body_bytes,
        api_keys=api_keys,
        rate_limit_rps=rate_limit_rps,
        rate_limit_burst=rate_limit_burst,
    )

    def snap_contact(payload: dict[str, Any]) -> dict[str, Any]:
        cid = str(payload.get("contact_id", ""))
        return {"contact": crm_db.get_row("contacts", "contact_id", cid)}

    def rollback_contact(payload: dict[str, Any], snapshot: dict[str, Any], _resp: Any) -> dict[str, Any]:
        cid = str(payload.get("contact_id", ""))
        crm_db.restore_table_row("contacts", "contact_id", cid, snapshot.get("contact"))
        return {"restored_contact_id": cid, "previous": snapshot.get("contact")}

    def snap_deal(payload: dict[str, Any]) -> dict[str, Any]:
        did = str(payload.get("deal_id", ""))
        return {"deal": crm_db.get_row("deals", "deal_id", did)}

    def rollback_deal(payload: dict[str, Any], snapshot: dict[str, Any], _resp: Any) -> dict[str, Any]:
        did = str(payload.get("deal_id", ""))
        crm_db.restore_table_row("deals", "deal_id", did, snapshot.get("deal"))
        return {"restored_deal_id": did, "previous": snapshot.get("deal")}

    def snap_task(payload: dict[str, Any]) -> dict[str, Any]:
        tid = str(payload.get("task_id", ""))
        return {"task": crm_db.get_row("tasks", "task_id", tid)}

    def rollback_task(payload: dict[str, Any], snapshot: dict[str, Any], _resp: Any) -> dict[str, Any]:
        tid = str(payload.get("task_id", ""))
        crm_db.restore_table_row("tasks", "task_id", tid, snapshot.get("task"))
        return {"restored_task_id": tid, "previous": snapshot.get("task")}

    def snap_note(payload: dict[str, Any]) -> dict[str, Any]:
        nid = str(payload.get("note_id", ""))
        return {"note": crm_db.get_row("notes", "note_id", nid)}

    def rollback_note(payload: dict[str, Any], snapshot: dict[str, Any], _resp: Any) -> dict[str, Any]:
        nid = str(payload.get("note_id", ""))
        crm_db.restore_table_row("notes", "note_id", nid, snapshot.get("note"))
        return {"restored_note_id": nid, "previous": snapshot.get("note")}

    def snap_archive_contact(payload: dict[str, Any]) -> dict[str, Any]:
        cid = str(payload.get("contact_id", ""))
        with crm_db._lock:
            deals = [
                dict(r) for r in crm_db._conn.execute("SELECT * FROM deals WHERE contact_id = ?", (cid,)).fetchall()
            ]
        return {
            "contact": crm_db.get_row("contacts", "contact_id", cid),
            "deals": deals,
        }

    def rollback_archive_contact(payload: dict[str, Any], snapshot: dict[str, Any], _resp: Any) -> dict[str, Any]:
        cid = str(payload.get("contact_id", ""))
        crm_db.restore_table_row("contacts", "contact_id", cid, snapshot.get("contact"))
        for deal_row in snapshot.get("deals", []):
            crm_db.restore_table_row("deals", "deal_id", str(deal_row["deal_id"]), deal_row)
        return {"restored_contact_id": cid, "restored_deals": len(snapshot.get("deals", []))}

    @app.post("/crm/contacts", response_model=ContactRecord)
    @agent_action(
        name="create_contact",
        description="Create a new B2B CRM contact with tier (free, pro, enterprise) and lifecycle status.",
        snapshot_fn=snap_contact,
        rollback_fn=rollback_contact,
        side_effects=["inserts_contact_row"],
        example_payload={
            "contact_id": "c_104",
            "name": "Diana Prince",
            "email": "diana@themyscira.io",
            "company": "Themyscira Systems",
            "tier": "enterprise",
            "status": "active",
        },
    )
    async def create_contact(body: ContactCreateRequest) -> ContactRecord:
        existing = crm_db.get_row("contacts", "contact_id", body.contact_id)
        if existing is not None:
            raise AgentActionError(
                f"Contact '{body.contact_id}' already exists.",
                error_code="CONTACT_ALREADY_EXISTS",
                status_code=409,
                field_hints=[
                    FieldErrorHint(
                        field="contact_id",
                        issue=f"contact_id '{body.contact_id}' is already in use",
                        expected_type="string (unique contact_id)",
                        suggested_fix="Provide a new unique contact_id or use update_contact_tier.",
                        example_value=f"{body.contact_id}_new",
                    )
                ],
            )
        with crm_db._lock, crm_db._conn:
            crm_db._conn.execute(
                "INSERT INTO contacts (contact_id, name, email, company, tier, status) VALUES (?, ?, ?, ?, ?, ?)",
                (body.contact_id, body.name, body.email, body.company, body.tier, body.status),
            )
        return ContactRecord(**body.model_dump())

    @app.patch("/crm/contacts/{contact_id}/tier", response_model=ContactRecord)
    @agent_action(
        name="update_contact_tier",
        description="Upgrade or downgrade a contact's subscription tier and optionally update lifecycle status.",
        snapshot_fn=snap_contact,
        rollback_fn=rollback_contact,
        side_effects=["updates_contact_tier"],
        example_payload={"tier": "enterprise", "status": "active"},
    )
    async def update_contact_tier(contact_id: str, body: ContactTierUpdateRequest) -> ContactRecord:
        row = crm_db.get_row("contacts", "contact_id", contact_id)
        if row is None:
            raise AgentActionError(
                f"Contact '{contact_id}' was not found.",
                error_code="CONTACT_NOT_FOUND",
                status_code=404,
                field_hints=[
                    FieldErrorHint(
                        field="contact_id",
                        issue="No contact exists with this ID",
                        expected_type="string (existing contact_id)",
                        allowed_values=["c_101", "c_102", "c_103"],
                        suggested_fix="Use an existing contact_id such as 'c_101' or create the contact first.",
                        example_value="c_101",
                    )
                ],
            )
        new_status = body.status if body.status is not None else row["status"]
        with crm_db._lock, crm_db._conn:
            crm_db._conn.execute(
                "UPDATE contacts SET tier = ?, status = ? WHERE contact_id = ?",
                (body.tier, new_status, contact_id),
            )
        updated = crm_db.get_row("contacts", "contact_id", contact_id)
        assert updated is not None
        return ContactRecord(**updated)

    @app.post("/crm/deals", response_model=DealRecord)
    @agent_action(
        name="create_deal",
        description="Create a new sales opportunity linked to an existing contact_id.",
        snapshot_fn=snap_deal,
        rollback_fn=rollback_deal,
        side_effects=["inserts_deal_row"],
        example_payload={
            "deal_id": "d_203",
            "contact_id": "c_101",
            "title": "Acme Global Platform License",
            "amount": 85000.0,
            "stage": "qualified",
            "discount_pct": 0.0,
        },
    )
    async def create_deal(body: DealCreateRequest) -> DealRecord:
        contact = crm_db.get_row("contacts", "contact_id", body.contact_id)
        if contact is None:
            raise AgentActionError(
                f"Cannot create deal: contact '{body.contact_id}' does not exist.",
                error_code="FOREIGN_KEY_CONTACT_MISSING",
                status_code=400,
                field_hints=[
                    FieldErrorHint(
                        field="contact_id",
                        issue=f"Referenced contact_id '{body.contact_id}' does not exist",
                        expected_type="string",
                        allowed_values=["c_101", "c_102", "c_103"],
                        suggested_fix="Set contact_id to an existing contact (e.g. 'c_101') or call create_contact first.",
                        example_value="c_101",
                    )
                ],
                retry_example={
                    "deal_id": body.deal_id,
                    "contact_id": "c_101",
                    "title": body.title,
                    "amount": body.amount,
                    "stage": body.stage,
                    "discount_pct": body.discount_pct,
                },
            )
        with crm_db._lock, crm_db._conn:
            crm_db._conn.execute(
                "INSERT INTO deals (deal_id, contact_id, title, amount, stage, discount_pct) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    body.deal_id,
                    body.contact_id,
                    body.title,
                    body.amount,
                    body.stage,
                    body.discount_pct,
                ),
            )
        return DealRecord(**body.model_dump())

    @app.patch("/crm/deals/{deal_id}/stage", response_model=DealRecord)
    @agent_action(
        name="advance_deal_stage",
        description="Transition a deal to a new pipeline stage (prospecting, qualified, proposal, negotiation, closed_won, closed_lost).",
        snapshot_fn=snap_deal,
        rollback_fn=rollback_deal,
        side_effects=["updates_deal_stage"],
        example_payload={"stage": "proposal"},
    )
    async def advance_deal_stage(deal_id: str, body: DealStageUpdateRequest) -> DealRecord:
        row = crm_db.get_row("deals", "deal_id", deal_id)
        if row is None:
            raise AgentActionError(
                f"Deal '{deal_id}' not found.",
                error_code="DEAL_NOT_FOUND",
                status_code=404,
                field_hints=[
                    FieldErrorHint(
                        field="deal_id",
                        issue="Deal ID does not exist",
                        expected_type="string",
                        allowed_values=["d_201", "d_202"],
                        suggested_fix="Use an existing deal_id such as 'd_201'.",
                        example_value="d_201",
                    )
                ],
            )
        with crm_db._lock, crm_db._conn:
            crm_db._conn.execute(
                "UPDATE deals SET stage = ? WHERE deal_id = ?",
                (body.stage, deal_id),
            )
        updated = crm_db.get_row("deals", "deal_id", deal_id)
        assert updated is not None
        return DealRecord(**updated)

    @app.patch("/crm/deals/{deal_id}/discount", response_model=DealRecord)
    @agent_action(
        name="apply_deal_discount",
        description="Apply a percentage discount (0-50%) to a deal and recalculate net contract amount.",
        snapshot_fn=snap_deal,
        rollback_fn=rollback_deal,
        side_effects=["updates_deal_discount_and_amount"],
        example_payload={"discount_pct": 10.0},
    )
    async def apply_deal_discount(deal_id: str, body: DealDiscountRequest) -> DealRecord:
        row = crm_db.get_row("deals", "deal_id", deal_id)
        if row is None:
            raise AgentActionError(
                f"Deal '{deal_id}' not found.",
                error_code="DEAL_NOT_FOUND",
                status_code=404,
            )
        contact = crm_db.get_row("contacts", "contact_id", str(row["contact_id"]))
        if body.discount_pct > 20.0 and contact and contact["tier"] != "enterprise":
            raise AgentActionError(
                f"Discounts above 20% require an 'enterprise' tier contact (current tier: '{contact['tier']}').",
                error_code="DISCOUNT_POLICY_VIOLATION",
                status_code=400,
                field_hints=[
                    FieldErrorHint(
                        field="discount_pct",
                        issue=f"Requested {body.discount_pct}% exceeds 20.0% cap for non-enterprise tier '{contact['tier']}'",
                        expected_type="number (<= 20.0 for non-enterprise, <= 50.0 for enterprise)",
                        constraints={"minimum": 0.0, "maximum": 20.0},
                        suggested_fix="Set discount_pct <= 20.0 or upgrade the contact to 'enterprise' tier first.",
                        example_value=15.0,
                    )
                ],
                retry_example={"discount_pct": 15.0},
            )
        base_amount = float(row["amount"]) / (1.0 - float(row["discount_pct"]) / 100.0)
        new_amount = round(base_amount * (1.0 - body.discount_pct / 100.0), 2)
        with crm_db._lock, crm_db._conn:
            crm_db._conn.execute(
                "UPDATE deals SET discount_pct = ?, amount = ? WHERE deal_id = ?",
                (body.discount_pct, new_amount, deal_id),
            )
        updated = crm_db.get_row("deals", "deal_id", deal_id)
        assert updated is not None
        return DealRecord(**updated)

    @app.post("/crm/tasks", response_model=TaskRecord)
    @agent_action(
        name="create_task",
        description="Create a follow-up task linked to a deal with priority (low, medium, high, urgent).",
        snapshot_fn=snap_task,
        rollback_fn=rollback_task,
        side_effects=["inserts_task_row"],
        example_payload={
            "task_id": "t_301",
            "deal_id": "d_201",
            "assignee": "ae_sarah",
            "title": "Schedule legal redline call",
            "priority": "high",
        },
    )
    async def create_task(body: TaskCreateRequest) -> TaskRecord:
        deal = crm_db.get_row("deals", "deal_id", body.deal_id)
        if deal is None:
            raise AgentActionError(
                f"Deal '{body.deal_id}' does not exist.",
                error_code="FOREIGN_KEY_DEAL_MISSING",
                status_code=400,
                field_hints=[
                    FieldErrorHint(
                        field="deal_id",
                        issue="Referenced deal_id does not exist",
                        expected_type="string",
                        allowed_values=["d_201", "d_202"],
                        suggested_fix="Set deal_id to an existing deal such as 'd_201'.",
                        example_value="d_201",
                    )
                ],
                retry_example={
                    "task_id": body.task_id,
                    "deal_id": "d_201",
                    "assignee": body.assignee,
                    "title": body.title,
                    "priority": body.priority,
                },
            )
        with crm_db._lock, crm_db._conn:
            crm_db._conn.execute(
                "INSERT INTO tasks (task_id, deal_id, assignee, title, priority, completed) VALUES (?, ?, ?, ?, ?, 0)",
                (body.task_id, body.deal_id, body.assignee, body.title, body.priority),
            )
        return TaskRecord(**body.model_dump(), completed=False)

    @app.post("/crm/tasks/{task_id}/complete", response_model=TaskRecord)
    @agent_action(
        name="complete_task",
        description="Mark a CRM follow-up task as completed.",
        snapshot_fn=snap_task,
        rollback_fn=rollback_task,
        side_effects=["marks_task_completed"],
        example_payload={},
    )
    async def complete_task(task_id: str) -> TaskRecord:
        row = crm_db.get_row("tasks", "task_id", task_id)
        if row is None:
            raise AgentActionError(
                f"Task '{task_id}' not found.",
                error_code="TASK_NOT_FOUND",
                status_code=404,
                field_hints=[
                    FieldErrorHint(
                        field="task_id",
                        issue="Task ID does not exist",
                        expected_type="string",
                        allowed_values=["t_300"],
                        suggested_fix="Use an existing task_id such as 't_300'.",
                        example_value="t_300",
                    )
                ],
            )
        with crm_db._lock, crm_db._conn:
            crm_db._conn.execute("UPDATE tasks SET completed = 1 WHERE task_id = ?", (task_id,))
        updated = crm_db.get_row("tasks", "task_id", task_id)
        assert updated is not None
        return TaskRecord(**{**updated, "completed": bool(updated["completed"])})

    @app.post("/crm/notes", response_model=NoteRecord)
    @agent_action(
        name="add_contact_note",
        description="Attach an audit or call note to a CRM contact.",
        snapshot_fn=snap_note,
        rollback_fn=rollback_note,
        side_effects=["inserts_note_row"],
        example_payload={
            "note_id": "n_401",
            "contact_id": "c_101",
            "body": "CFO approved annual billing terms.",
            "visibility": "internal",
        },
    )
    async def add_contact_note(body: NoteCreateRequest) -> NoteRecord:
        contact = crm_db.get_row("contacts", "contact_id", body.contact_id)
        if contact is None:
            raise AgentActionError(
                f"Contact '{body.contact_id}' not found.",
                error_code="CONTACT_NOT_FOUND",
                status_code=404,
                field_hints=[
                    FieldErrorHint(
                        field="contact_id",
                        issue="Target contact_id does not exist",
                        expected_type="string",
                        allowed_values=["c_101", "c_102", "c_103"],
                        suggested_fix="Specify a valid contact_id such as 'c_101'.",
                        example_value="c_101",
                    )
                ],
            )
        with crm_db._lock, crm_db._conn:
            crm_db._conn.execute(
                "INSERT INTO notes (note_id, contact_id, body, visibility) VALUES (?, ?, ?, ?)",
                (body.note_id, body.contact_id, body.body, body.visibility),
            )
        return NoteRecord(**body.model_dump())

    @app.post("/crm/contacts/{contact_id}/archive", response_model=ContactRecord)
    @agent_action(
        name="archive_contact",
        description="Archive a contact and optionally reassign their open deals to another contact.",
        destructive=True,
        require_dry_run=False,
        snapshot_fn=snap_archive_contact,
        rollback_fn=rollback_archive_contact,
        side_effects=["archives_contact", "reassigns_open_deals"],
        example_payload={
            "reason": "Consolidated under parent account",
            "reassign_open_deals_to": "c_101",
        },
    )
    async def archive_contact(contact_id: str, body: ArchiveContactRequest) -> ContactRecord:
        contact = crm_db.get_row("contacts", "contact_id", contact_id)
        if contact is None:
            raise AgentActionError(
                f"Contact '{contact_id}' not found.",
                error_code="CONTACT_NOT_FOUND",
                status_code=404,
            )
        with crm_db._lock:
            open_deals = [
                dict(r)
                for r in crm_db._conn.execute(
                    "SELECT * FROM deals WHERE contact_id = ? AND stage NOT IN ('closed_won', 'closed_lost')",
                    (contact_id,),
                ).fetchall()
            ]
        if open_deals and not body.reassign_open_deals_to:
            raise AgentActionError(
                f"Contact '{contact_id}' has {len(open_deals)} open deal(s); 'reassign_open_deals_to' is required before archiving.",
                error_code="OPEN_DEALS_REQUIRE_REASSIGNMENT",
                status_code=409,
                field_hints=[
                    FieldErrorHint(
                        field="reassign_open_deals_to",
                        issue="Cannot archive contact owning active deals without reassignment target",
                        expected_type="string (active contact_id)",
                        allowed_values=["c_101", "c_103"],
                        suggested_fix="Provide 'reassign_open_deals_to': 'c_101' to transfer open deals before archiving.",
                        example_value="c_101",
                    )
                ],
                retry_example={
                    "reason": body.reason,
                    "reassign_open_deals_to": "c_101",
                },
            )
        with crm_db._lock, crm_db._conn:
            if open_deals and body.reassign_open_deals_to:
                crm_db._conn.execute(
                    "UPDATE deals SET contact_id = ? WHERE contact_id = ?",
                    (body.reassign_open_deals_to, contact_id),
                )
            crm_db._conn.execute(
                "UPDATE contacts SET status = 'archived' WHERE contact_id = ?",
                (contact_id,),
            )
        updated = crm_db.get_row("contacts", "contact_id", contact_id)
        assert updated is not None
        return ContactRecord(**updated)

    @app.get("/crm/summary")
    @agent_action(
        name="get_pipeline_summary",
        description="Read-only summary of all CRM contacts, active deals, open tasks, and total pipeline value.",
        read_only=True,
        side_effects=[],
    )
    async def get_pipeline_summary() -> dict[str, Any]:
        state = crm_db.dump_state()
        total_pipeline = sum(float(d["amount"]) for d in state["deals"])
        return {
            "contact_count": len(state["contacts"]),
            "deal_count": len(state["deals"]),
            "open_task_count": sum(1 for t in state["tasks"] if not t["completed"]),
            "note_count": len(state["notes"]),
            "total_pipeline_usd": round(total_pipeline, 2),
        }

    sdk.mount(app)
    return app, sdk, crm_db
