"""T5 lane (a): no-extra import lane.

Verifies in a subprocess that `agent_native_sdk` imports and the documented
surfaces behave correctly when the optional `cryptography` extra is absent:
core package import stays clean, `RemoteJWKSFetcher` and asymmetric
`JWTVerifier` configuration raise `ImportError` with the install hint, and
HS256-only verification still works.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

_SUBPROCESS_SCRIPT = r'''
import sys


class _CryptoBlocker:
    """Meta-path blocker simulating an env without the [crypto] extra."""

    def find_spec(self, fullname, path=None, target=None):
        if fullname == "cryptography" or fullname.startswith("cryptography."):
            raise ImportError("No module named 'cryptography' (blocked for test)")
        return None


sys.meta_path.insert(0, _CryptoBlocker())
for mod in [m for m in sys.modules if m == "cryptography" or m.startswith("cryptography.")]:
    del sys.modules[mod]

import agent_native_sdk  # noqa: E402 — must import cleanly without [crypto]
from agent_native_sdk.jwks import RemoteJWKSFetcher  # noqa: E402
from agent_native_sdk.jwt_auth import JWTVerifier  # noqa: E402

try:
    RemoteJWKSFetcher("https://idp.example.com/jwks.json", autostart=False)
except ImportError as exc:
    assert "agent-native-sdk[crypto]" in str(exc), str(exc)
else:
    raise SystemExit("RemoteJWKSFetcher did not raise ImportError without crypto")

try:
    JWTVerifier(public_keys_by_kid={"kid-1": "cHVibGlj"})
except ImportError as exc:
    assert "agent-native-sdk[crypto]" in str(exc), str(exc)
else:
    raise SystemExit("JWTVerifier(public_keys_by_kid=...) did not raise ImportError")

# HS256 symmetric path must remain fully functional without the extra.
import base64  # noqa: E402
import hashlib  # noqa: E402
import hmac  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


secret = b"no-extra-lane-secret"
header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
payload = _b64(
    json.dumps({"sub": "u1", "org_id": "org_a", "exp": int(time.time()) + 300}).encode()
)
sig = _b64(hmac.new(secret, f"{header}.{payload}".encode(), hashlib.sha256).digest())
token = f"{header}.{payload}.{sig}"
claims = JWTVerifier(secret=secret).verify_token(token)
assert claims["org_id"] == "org_a"
print("NO_EXTRA_LANE_OK")
'''


def test_no_extra_lane_imports_and_hints() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    proc = subprocess.run(
        [sys.executable, "-c", _SUBPROCESS_SCRIPT],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"no-extra lane failed:\n{proc.stdout}\n{proc.stderr}"
    assert "NO_EXTRA_LANE_OK" in proc.stdout
