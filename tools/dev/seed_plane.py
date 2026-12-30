"""Seed a dev control-plane with real-looking data for console audits.

Pure stdlib — run with any Python 3.11+:

    PLANE_BOOTSTRAP_TOKEN=dev-bootstrap \
    PLANE_SQLITE_PATH=/tmp/plane_dev/plane.db \
    PLANE_PULL_MASTER_KEY=$(python -c "import secrets,base64;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())") \
    python -m agent_native_control_plane &

    python tools/dev/seed_plane.py            # seeds, prints the owner secret
    python tools/dev/seed_plane.py --base http://localhost:8400

Writes the rotated owner secret to ``<statedir>/owner.secret`` for
``audit_drive.mjs`` to consume.
"""

import argparse
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
import uuid
from http.cookiejar import CookieJar

SCHEMA = "agent-sdk-egress/1"


def call(base, method, path, body=None, headers=None, opener=None):
    req = urllib.request.Request(
        base + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        op = opener.open(req) if opener else urllib.request.urlopen(req)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
    with op as r:
        return r.status, json.loads(r.read() or b"{}")


def ingest(base, secret, org, cluster_instance, batch):
    body = {
        "schema_version": SCHEMA,
        "cluster_instance_id": cluster_instance,
        "batch_id": f"batch_{uuid.uuid4().hex[:8]}",
        "events": batch,
    }
    status, res = call(
        base, "POST", "/v1/ingest/events", body,
        {"Authorization": f"Bearer {secret}"},
    )
    if status != 200:
        raise SystemExit(f"ingest {org} failed {status}: {res}")
    return res


def events_for(org, cluster, n_committed, n_pending):
    out = []
    for i in range(n_committed):
        out.append({
            "event_uuid": str(uuid.uuid4()),
            "schema_version": SCHEMA,
            "kind": "record.committed",
            "state": "COMMIT_CONFIRMED",
            "org_id": org,
            "cluster_instance_id": f"ci-{cluster}",
            "cluster_id": cluster,
            "occurred_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "record_seq": i + 1,
            "payload": {"reversibility": "compensating", "op": "crm.contact.upsert"},
        })
    for i in range(n_pending):
        out.append({
            "event_uuid": str(uuid.uuid4()),
            "schema_version": SCHEMA,
            "kind": "record.committed",
            "state": "PENDING",
            "org_id": org,
            "cluster_instance_id": f"ci-{cluster}",
            "cluster_id": cluster,
            "occurred_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "record_seq": n_committed + i + 1,
            "payload": {"reversibility": "none", "op": "crm.note.create"},
        })
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8400")
    ap.add_argument("--admin", default=os.environ.get("PLANE_BOOTSTRAP_TOKEN", "dev-bootstrap"))
    ap.add_argument("--statedir", default="/tmp/plane_dev")
    args = ap.parse_args()
    base, admin = args.base, args.admin

    cj = CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    status, boot = call(base, "POST", "/v1/auth/bootstrap",
                        {"email": "owner@dev.local"}, {"X-Admin-Token": admin}, opener)
    if status == 409:
        print("bootstrap already used; reusing existing owner (secret file must exist)")
    elif status != 200:
        raise SystemExit(f"bootstrap failed {status}: {boot}")
    else:
        status, rot = call(base, "POST", "/v1/auth/rotate",
                           {"secret": boot["secret"]}, opener=opener)
        if status != 200:
            raise SystemExit(f"rotate failed {status}: {rot}")
        os.makedirs(args.statedir, exist_ok=True)
        with open(os.path.join(args.statedir, "owner.secret"), "w") as f:
            f.write(rot["secret"])
        print("owner rotated; secret written to", os.path.join(args.statedir, "owner.secret"))

    plan = [("acme", ["prod-live", "staging-live"], (6, 2)),
            ("globex", ["legacy-live"], (2, 1))]
    for org, clusters, (n_commit, n_pend) in plan:
        status, key = call(base, "POST", "/v1/keys",
                           {"org_id": org, "scopes": ["ingest-write", "ingest-read"]},
                           {"X-Admin-Token": admin})
        if status != 200:
            raise SystemExit(f"key mint {org} failed {status}: {key}")
        secret = key["secret"]
        for cluster in clusters:
            res = ingest(base, secret, org, f"ci-{cluster}",
                         events_for(org, cluster, n_commit, n_pend))
            print(f"ingested {org}/{cluster}: {res.get('accepted', res)}")
            status, pc = call(base, "POST", "/v1/pull/clusters",
                              {"cluster_id": cluster, "org_id": org,
                               "endpoint_url": base, "secret": secret},
                              {"X-Admin-Token": admin})
            if status != 200:
                raise SystemExit(f"pull register {cluster} failed {status}: {pc}")
            status, poll = call(base, "POST", f"/v1/pull/clusters/{cluster}/poll",
                                {}, {"X-Admin-Token": admin})
            print(f"pull {cluster}: {status} {poll.get('status')} err={poll.get('error')}")

    # second operator (auditor) so the team view has rows
    status, inv = call(base, "POST", "/v1/auth/users",
                       {"email": "auditor@dev.local", "role": "auditor"}, opener=opener)
    print("auditor invite:", status, "ok" if status == 200 else inv)
    print("done — log in at", base + "/console")


if __name__ == "__main__":
    sys.exit(main())
