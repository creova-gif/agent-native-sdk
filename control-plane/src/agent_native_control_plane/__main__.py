"""``python -m agent_native_control_plane`` — uvicorn entry."""

from __future__ import annotations

import os


def main() -> None:
    import uvicorn

    uvicorn.run(
        "agent_native_control_plane.app:create_app",
        factory=True,
        host=os.environ.get("PLANE_HOST", "127.0.0.1"),
        # PLANE_PORT wins; PORT is the PaaS convention (Railway/Render).
        port=int(
            os.environ.get("PLANE_PORT") or os.environ.get("PORT", "8400")
        ),
    )


if __name__ == "__main__":
    main()
