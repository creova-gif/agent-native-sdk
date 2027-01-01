"""T7 (EXP-E / D7+D11): versioned manifests + audit export.

Covers manifest publish/supersede/rollback/conflict semantics across both
manifest store backends, JSONL export + SHA-256 checksum verification
(including tamper detection), org-scoped export auth, range bounds, and
the HTTP surface.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Generator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from agent_native_sdk import (
    EXPORT_MAX_RANGE,
    AgentNativeSDK,
    AuditExporter,
    InMemoryIdempotencyStore,
    InMemoryManifestStore,
    ManifestError,
    ManifestRegistry,
    SQLiteManifestStore,
    agent_action,
    verify_export_files,
    write_export_files,
)
from agent_native_sdk.manifest import ManifestStore
from agent_native_sdk.manifest import main as manifest_cli_main
from agent_native_sdk.store import IdempotencyStore, RecordRangePage

ORG_A = "org_a"
ORG_B = "org_b"


def _spec(tools: list[str]) -> dict[str, Any]:
    return {"schema_version": "2025-03-26", "app_name": "t", "tools": [{"name": n} for n in tools]}


@pytest.fixture(params=["memory", "sqlite"])
def manifest_store(request: pytest.FixtureRequest) -> Generator[ManifestStore, None, None]:
    store = InMemoryManifestStore() if request.param == "memory" else SQLiteManifestStore(":memory:")
    yield store
    store.close()


def _registry(store: ManifestStore) -> ManifestRegistry:
    return ManifestRegistry(store)


def test_publish_supersedes_and_lists(manifest_store: ManifestStore) -> None:
    reg = _registry(manifest_store)
    reg.publish(org_id=ORG_A, name="tools", version="1.0.0", spec=_spec(["a"]), actor="ci")
    reg.publish(org_id=ORG_A, name="tools", version="1.1.0", spec=_spec(["a", "b"]), actor="ci")

    current = reg.current(ORG_A, "tools")
    assert current is not None and current.version == "1.1.0" and current.state == "PUBLISHED"
    v1 = reg.get_version(ORG_A, "tools", "1.0.0")
    assert v1 is not None and v1.state == "SUPERSEDED" and v1.superseded_at is not None
    versions = reg.list_versions(ORG_A, "tools")
    assert [v.version for v in versions] == ["1.0.0", "1.1.0"]


def test_publish_version_conflict_rejected(manifest_store: ManifestStore) -> None:
    reg = _registry(manifest_store)
    reg.publish(org_id=ORG_A, name="tools", version="1.0.0", spec=_spec(["a"]))
    with pytest.raises(ManifestError) as exc:
        reg.publish(org_id=ORG_A, name="tools", version="1.0.0", spec=_spec(["a", "x"]))
    assert exc.value.error_code == "MANIFEST_VERSION_CONFLICT" and exc.value.status_code == 409


def test_publish_validates_version_and_name(manifest_store: ManifestStore) -> None:
    reg = _registry(manifest_store)
    for bad in ["1.2", "v1.0.0", "1.0.0/../etc", "1.0.0;rm", ""]:
        with pytest.raises(ManifestError):
            reg.publish(org_id=ORG_A, name="tools", version=bad, spec={})
    with pytest.raises(ManifestError):
        reg.publish(org_id=ORG_A, name="../escape", version="1.0.0", spec={})


def test_rollback_restores_prior_version(manifest_store: ManifestStore) -> None:
    reg = _registry(manifest_store)
    reg.publish(org_id=ORG_A, name="tools", version="1.0.0", spec=_spec(["a"]))
    reg.publish(org_id=ORG_A, name="tools", version="2.0.0", spec=_spec(["a", "b"]))

    restored = reg.rollback(org_id=ORG_A, name="tools", version="1.0.0", actor="ops")
    assert restored.state == "PUBLISHED"
    assert reg.current(ORG_A, "tools").version == "1.0.0"  # type: ignore[union-attr]
    assert reg.get_version(ORG_A, "tools", "2.0.0").state == "SUPERSEDED"  # type: ignore[union-attr]


def test_rollback_unknown_and_current_rejected(manifest_store: ManifestStore) -> None:
    reg = _registry(manifest_store)
    reg.publish(org_id=ORG_A, name="tools", version="1.0.0", spec={})
    with pytest.raises(ManifestError) as exc:
        reg.rollback(org_id=ORG_A, name="tools", version="9.9.9")
    assert exc.value.error_code == "MANIFEST_VERSION_NOT_FOUND" and exc.value.status_code == 404
    with pytest.raises(ManifestError) as exc2:
        reg.rollback(org_id=ORG_A, name="tools", version="1.0.0")
    assert exc2.value.error_code == "MANIFEST_ALREADY_CURRENT"


def test_manifest_org_isolation(manifest_store: ManifestStore) -> None:
    reg = _registry(manifest_store)
    reg.publish(org_id=ORG_A, name="tools", version="1.0.0", spec=_spec(["a"]))
    assert reg.current(ORG_B, "tools") is None
    assert reg.list_versions(ORG_B, "tools") == []


def test_diff_reports_added_removed_changed(manifest_store: ManifestStore) -> None:
    reg = _registry(manifest_store)
    reg.publish(org_id=ORG_A, name="tools", version="1.0.0", spec=_spec(["a", "b"]))
    reg.publish(
        org_id=ORG_A,
        name="tools",
        version="2.0.0",
        spec={"schema_version": "2025-03-26", "tools": [{"name": "a", "desc": "x"}, {"name": "c"}]},
    )
    diff = reg.diff(ORG_A, "tools", base_version="1.0.0", target_version="2.0.0")
    assert diff == {"added": ["c"], "removed": ["b"], "changed": ["a"]}


def _seed_records(store: IdempotencyStore, org: str, keys: list[str]) -> None:
    for i, key in enumerate(keys):
        outcome = store.reserve_execution(
            org_id=org,
            idempotency_key=key,
            transaction_id=f"tx_{i}",
            action_name="act",
            method="POST",
            path="/x",
            request_fingerprint=f"fp_{key}",
            request_payload={"i": i},
            require_dry_run=False,
        )
        assert outcome.state == "RESERVED"
        assert store.commit_execution(
            org_id=org,
            idempotency_key=key,
            lease_token=outcome.lease_token,
            pre_state_snapshot={},
            status_code=200,
            response_body={"ok": i},
        )


def test_export_manifest_and_verify_roundtrip(tmp_path: Path) -> None:
    records = InMemoryIdempotencyStore()
    manifests = SQLiteManifestStore(":memory:")
    _seed_records(records, ORG_A, ["k1", "k2", "k3"])
    _seed_records(records, ORG_B, ["other1"])

    jsonl_path, manifest_path = write_export_files(
        records, manifests, org_id=ORG_A, seq_lo=1, seq_hi=100, out_dir=tmp_path, actor="auditor"
    )
    lines = jsonl_path.read_bytes().splitlines()
    assert len(lines) == 3
    for line in lines:
        entry = json.loads(line)
        assert entry["org_id"] == ORG_A and "response_body" in entry

    manifest = json.loads(manifest_path.read_text())
    assert manifest["count"] == 3 and manifest["org_id"] == ORG_A
    assert manifest["chain_sha256"] and len(manifest["entry_sha256"]) == 3

    result = verify_export_files(jsonl_path, manifest_path)
    assert result.ok and result.entries_checked == 3

    # export event recorded for audit retrieval
    events = manifests.list_events(ORG_A, kind="export")
    assert len(events) == 1 and events[0].ref_id == manifest["export_id"]


def test_export_tamper_and_truncation_detected(tmp_path: Path) -> None:
    records = InMemoryIdempotencyStore()
    manifests = InMemoryManifestStore()
    _seed_records(records, ORG_A, ["k1", "k2"])
    jsonl_path, manifest_path = write_export_files(
        records, manifests, org_id=ORG_A, seq_lo=1, seq_hi=50, out_dir=tmp_path, actor="a"
    )

    # byte flip
    data = bytearray(jsonl_path.read_bytes())
    data[10] ^= 0xFF
    jsonl_path.write_bytes(bytes(data))
    assert not verify_export_files(jsonl_path, manifest_path).ok

    # truncation
    jsonl_path.write_bytes(jsonl_path.read_bytes()[: len(jsonl_path.read_bytes()) // 2])
    result = verify_export_files(jsonl_path, manifest_path)
    assert not result.ok and any("count" in e or "length" in e or "chain" in e for e in result.errors)


def test_export_empty_range_valid(tmp_path: Path) -> None:
    records = InMemoryIdempotencyStore()
    manifests = InMemoryManifestStore()
    jsonl_path, manifest_path = write_export_files(
        records, manifests, org_id=ORG_A, seq_lo=1, seq_hi=10, out_dir=tmp_path, actor="a"
    )
    manifest = json.loads(manifest_path.read_text())
    assert manifest["count"] == 0 and manifest["entry_sha256"] == []
    assert jsonl_path.read_bytes() == b""
    assert verify_export_files(jsonl_path, manifest_path).ok


def test_export_range_bounds() -> None:
    records = InMemoryIdempotencyStore()
    manifests = InMemoryManifestStore()
    for bad in [(0, 5), (5, 4), (1, EXPORT_MAX_RANGE + 2)]:
        with pytest.raises(ManifestError):
            write_export_files(records, manifests, org_id=ORG_A, seq_lo=bad[0], seq_hi=bad[1], out_dir="/tmp/x", actor="a")


class _FlakyRangeStore(InMemoryIdempotencyStore):
    """Fails ``iter_records_range`` after ``fail_on_call`` successful calls."""

    def __init__(self, *, fail_on_call: int) -> None:
        super().__init__()
        self._calls = 0
        self._fail_on_call = fail_on_call

    def iter_records_range(
        self, org_id: str, seq_lo: int, seq_hi: int, *, limit: int = 500
    ) -> RecordRangePage:
        self._calls += 1
        if self._calls > self._fail_on_call:
            raise RuntimeError("store read failed mid-range")
        return super().iter_records_range(org_id, seq_lo, seq_hi, limit=limit)


def test_write_export_files_cleans_partial_on_mid_range_failure(tmp_path: Path) -> None:
    store = _FlakyRangeStore(fail_on_call=1)
    manifests = InMemoryManifestStore()
    _seed_records(store, ORG_A, [f"k{i}" for i in range(600)])

    with pytest.raises(RuntimeError, match="mid-range"):
        write_export_files(store, manifests, org_id=ORG_A, seq_lo=1, seq_hi=1000, out_dir=tmp_path, actor="a")

    # partial JSONL deleted, no manifest, no export event recorded
    assert list(tmp_path.glob("*.jsonl")) == []
    assert list(tmp_path.glob("*.manifest.json")) == []
    assert manifests.list_events(ORG_A, kind="export") == []


def test_iter_lines_and_record_only_on_completion() -> None:
    records = InMemoryIdempotencyStore()
    manifests = InMemoryManifestStore()
    _seed_records(records, ORG_A, ["k1", "k2", "k3"])
    exporter = AuditExporter(record_store=records, manifest_store=manifests)

    # aborted stream → no manifest recorded
    export_id, lines = exporter.iter_lines_and_record(org_id=ORG_A, seq_lo=1, seq_hi=10, actor="a")
    it = cast(Generator[bytes, None, None], iter(lines))
    assert next(it).endswith(b"\n")
    it.close()
    assert manifests.list_events(ORG_A, kind="export") == []

    # completed stream → manifest recorded with matching digests
    export_id2, lines2 = exporter.iter_lines_and_record(org_id=ORG_A, seq_lo=1, seq_hi=10, actor="a")
    body = b"".join(lines2)
    assert body.count(b"\n") == 3
    events = manifests.list_events(ORG_A, kind="export")
    assert len(events) == 1
    assert events[0].ref_id == export_id2 != export_id
    detail = events[0].detail
    assert detail["count"] == 3 and detail["export_id"] == export_id2
    assert len(detail["entry_sha256"]) == 3 and detail["chain_sha256"]


def test_signed_export_manifest_verifies() -> None:
    """P3 — optional HMAC-SHA256 signature adds authenticity on top of the
    SHA-256 integrity chain; unsigned stays the default."""
    records = InMemoryIdempotencyStore()
    manifests = InMemoryManifestStore()
    _seed_records(records, ORG_A, ["k1", "k2"])
    exporter = AuditExporter(
        record_store=records, manifest_store=manifests, signing_key="audit-key-1"
    )
    manifest = exporter.export_and_record(org_id=ORG_A, seq_lo=1, seq_hi=10, actor="a")

    sig = manifest.pop("signature")
    assert sig["algorithm"] == "hmac-sha256"
    assert sig["key_id"] == hashlib.sha256(b"audit-key-1").hexdigest()[:12]
    canonical = json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), default=str
    ).encode()
    expected = hmac.new(b"audit-key-1", canonical, hashlib.sha256).hexdigest()
    assert sig["value"] == expected
    # wrong key → different signature
    forged = hmac.new(b"audit-key-2", canonical, hashlib.sha256).hexdigest()
    assert forged != sig["value"]
    # recorded export event carries the signature too
    events = manifests.list_events(ORG_A, kind="export")
    assert events[0].detail["signature"]["value"] == expected
    # default exporter still emits unsigned manifests
    plain = AuditExporter(record_store=records, manifest_store=manifests)
    assert "signature" not in plain.build_manifest(
        org_id=ORG_A, seq_lo=1, seq_hi=10, actor="a"
    )


def test_sdk_ctor_threads_audit_signing_key() -> None:
    sdk = AgentNativeSDK(
        app_name="SignedApp",
        store=InMemoryIdempotencyStore(),
        audit_signing_key="audit-key-1",
    )
    assert sdk.audit_exporter.signing_key == "audit-key-1"


def test_verify_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    records = InMemoryIdempotencyStore()
    manifests = InMemoryManifestStore()
    _seed_records(records, ORG_A, ["k1"])
    jsonl_path, _ = write_export_files(
        records, manifests, org_id=ORG_A, seq_lo=1, seq_hi=10, out_dir=tmp_path, actor="a"
    )
    assert manifest_cli_main(["verify", str(jsonl_path)]) == 0
    assert "OK" in capsys.readouterr().out

    jsonl_path.write_bytes(jsonl_path.read_bytes() + b"tampered\n")
    assert manifest_cli_main(["verify", str(jsonl_path)]) == 1


class _Item(BaseModel):
    name: str


def _build_app() -> tuple[FastAPI, AgentNativeSDK]:
    app = FastAPI()
    sdk = AgentNativeSDK(
        app_name="ManifestApp",
        store=InMemoryIdempotencyStore(),
        manifest_store=SQLiteManifestStore(":memory:"),
        api_keys={"key_a": ORG_A, "key_b": ORG_B},
    )

    @app.post("/items")
    @agent_action(name="create_item", description="Create an item.", destructive=True)
    async def create_item(body: _Item) -> dict[str, Any]:
        return {"created": body.name}

    sdk.mount(app)
    return app, sdk


def test_http_manifest_lifecycle() -> None:
    app, _ = _build_app()
    client = TestClient(app)
    h = {"X-API-Key": "key_a"}

    res = client.post("/mcp/manifests/tools", json={"version": "1.0.0"}, headers=h)
    assert res.status_code == 201, res.text
    assert res.json()["state"] == "PUBLISHED"

    # snapshot default spec captured current tools
    ver = client.get("/mcp/manifests/tools/versions/1.0.0", headers=h)
    assert ver.status_code == 200
    assert any(t["name"] == "create_item" for t in ver.json()["spec"]["tools"])

    dup = client.post("/mcp/manifests/tools", json={"version": "1.0.0"}, headers=h)
    assert dup.status_code == 409 and dup.json()["error_code"] == "MANIFEST_VERSION_CONFLICT"

    bad = client.post("/mcp/manifests/tools", json={"version": "not-semver"}, headers=h)
    assert bad.status_code == 422

    cur = client.get("/mcp/manifests/tools", headers=h)
    assert cur.json()["current"]["version"] == "1.0.0"

    client.post("/mcp/manifests/tools", json={"version": "2.0.0"}, headers=h)
    diff = client.get("/mcp/manifests/tools/diff?base=1.0.0&target=2.0.0", headers=h)
    assert diff.status_code == 200 and diff.json()["diff"] == {"added": [], "removed": [], "changed": []}

    rb = client.post("/mcp/manifests/tools/rollback", json={"version": "1.0.0"}, headers=h)
    assert rb.status_code == 200 and rb.json()["state"] == "PUBLISHED"
    assert client.get("/mcp/manifests/tools", headers=h).json()["current"]["version"] == "1.0.0"


def test_http_manifest_org_isolation() -> None:
    app, _ = _build_app()
    client = TestClient(app)
    client.post("/mcp/manifests/tools", json={"version": "1.0.0"}, headers={"X-API-Key": "key_a"})
    other = client.get("/mcp/manifests/tools", headers={"X-API-Key": "key_b"})
    assert other.json()["current"] is None and other.json()["versions"] == []


def test_http_audit_export_org_scoped_and_verified(tmp_path: Path) -> None:
    app, sdk = _build_app()
    client = TestClient(app)
    for i in range(3):
        r = client.post("/items", json={"name": f"n{i}"}, headers={"X-API-Key": "key_a", "Idempotency-Key": f"ka{i}"})
        assert r.status_code == 200
    client.post("/items", json={"name": "b"}, headers={"X-API-Key": "key_b", "Idempotency-Key": "kb1"})

    res = client.get("/mcp/audit/export?from_seq=1&to_seq=100", headers={"X-API-Key": "key_a"})
    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(x) for x in res.text.strip().splitlines()]
    assert len(lines) == 3 and all(e["org_id"] == ORG_A for e in lines)
    export_id = res.headers["x-export-id"]
    assert export_id

    # org B sees only its own record
    res_b = client.get("/mcp/audit/export?from_seq=1&to_seq=100", headers={"X-API-Key": "key_b"})
    assert len(res_b.text.strip().splitlines()) == 1

    # exports list + manifest retrieval (count/chain known after stream completes)
    exports = client.get("/mcp/audit/exports", headers={"X-API-Key": "key_a"})
    assert exports.status_code == 200
    listed = {e["export_id"]: e for e in exports.json()["exports"]}
    assert export_id in listed and listed[export_id]["count"] == 3
    assert listed[export_id]["chain_sha256"]
    detail = client.get(f"/mcp/audit/exports/{export_id}", headers={"X-API-Key": "key_a"})
    assert detail.status_code == 200 and detail.json()["count"] == 3
    assert client.get(f"/mcp/audit/exports/{export_id}", headers={"X-API-Key": "key_b"}).status_code == 404

    # range bound + invalid params
    assert client.get("/mcp/audit/export?from_seq=1&to_seq=999999", headers={"X-API-Key": "key_a"}).status_code == 400
    assert client.get("/mcp/audit/export", headers={"X-API-Key": "key_a"}).status_code == 400

    # offline verify path via file API over same store
    jsonl, mpath = write_export_files(
        sdk.store, sdk.manifest_store, org_id=ORG_A, seq_lo=1, seq_hi=100, out_dir=tmp_path, actor="t"
    )
    assert verify_export_files(jsonl, mpath).ok
