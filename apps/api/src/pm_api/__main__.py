"""``python -m pm_api``: serve the API with our JSON logging instead of uvicorn's."""

from __future__ import annotations

import os

import uvicorn


def main() -> None:
    uvicorn.run(
        "pm_api.main:app",
        host=os.environ.get("HOST", "0.0.0.0"),  # noqa: S104 - container entrypoint
        port=int(os.environ.get("PORT", "8000")),
        log_config=None,
        access_log=False,
        proxy_headers=True,
    )


if __name__ == "__main__":
    main()
