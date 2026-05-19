"""Read-only workstate feed API routes."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Query

from daemon_state import DaemonState
from workstate_feed_adapter import DEFAULT_SINCE, WorkstateFeedAdapterError, fetch_workstate_feed


def register_workstate_routes(app: FastAPI, ds: DaemonState) -> None:
    """Register read-only workstate feed routes.

    `ds` is accepted for the same route-registration shape as the rest of the
    daemon, but this route deliberately does not read or mutate Sentinel state.
    """
    _ = ds

    @app.get("/workstate/feed")
    async def get_workstate_feed(
        run: str,
        since: str = DEFAULT_SINCE,
        limit: int = 50,
        event_types: list[str] | None = Query(default=None, alias="type"),
    ) -> dict:
        try:
            return fetch_workstate_feed(run, since=since, limit=limit, event_types=event_types)
        except WorkstateFeedAdapterError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
