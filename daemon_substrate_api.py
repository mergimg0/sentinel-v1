"""Read-only operational substrate API routes."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Query

from daemon_state import DaemonState
from substrate_status_adapter import DEFAULT_SINCE, SubstrateStatusAdapterError, fetch_substrate_feed, fetch_substrate_status


def register_substrate_routes(app: FastAPI, ds: DaemonState) -> None:
    """Register read-only substrate status/feed routes.

    `ds` is accepted for route-registration consistency. These routes do not
    read from or write to Sentinel project state.
    """
    _ = ds

    @app.get("/substrate/status")
    async def get_substrate_status(
        run: str,
        since: str = DEFAULT_SINCE,
        limit: int = 50,
    ) -> dict:
        try:
            return fetch_substrate_status(run, since=since, limit=limit)
        except SubstrateStatusAdapterError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/substrate/feed")
    async def get_substrate_feed(
        run: str,
        since: str = DEFAULT_SINCE,
        limit: int = 50,
        event_types: list[str] | None = Query(default=None, alias="type"),
    ) -> dict:
        try:
            return fetch_substrate_feed(run, since=since, limit=limit, event_types=event_types)
        except SubstrateStatusAdapterError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
