"""Read-only model arbiter status API routes."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException

from daemon_state import DaemonState
from model_status_adapter import DEFAULT_SINCE, ModelStatusAdapterError, fetch_model_status


def register_model_status_routes(app: FastAPI, ds: DaemonState) -> None:
    """Register read-only model arbiter status routes.

    `ds` is accepted for route-registration consistency, but this endpoint does
    not read or mutate Sentinel state.
    """
    _ = ds

    @app.get("/model/status")
    async def get_model_status(
        run: str,
        since: str = DEFAULT_SINCE,
        limit: int = 50,
    ) -> dict:
        try:
            return fetch_model_status(run, since=since, limit=limit)
        except ModelStatusAdapterError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
