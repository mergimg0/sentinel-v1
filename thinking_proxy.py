"""Thinking Block Interceptor Proxy.

Transparent HTTPS proxy between Claude Code and the Anthropic API.
Captures thinking_delta events from SSE streams without modifying
the response to Claude Code.

Usage:
    python3 thinking_proxy.py [--port 8443] [--upstream https://api.anthropic.com]

    Then start Claude Code with:
        ANTHROPIC_BASE_URL=http://localhost:8443 claude

Architecture:
    Claude Code → localhost:8443 → api.anthropic.com
                       │
                       └─ captures thinking_delta → stores to:
                          1. JSONL file (thinking_blocks.jsonl)
                          2. Sentinel daemon (/hook/stop enrichment)
                          3. Braintrust (if configured)

The proxy is fully transparent — Claude Code receives byte-identical
responses. Only the thinking content (which Claude Code discards
before writing to the JSONL transcript) is captured.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from aiohttp import web

import config

logger = logging.getLogger("thinking_proxy")

# Where captured thinking blocks are stored
STATE_DIR = config.STATE_DIR
THINKING_LOG = STATE_DIR / "thinking_blocks.jsonl"

UPSTREAM_DEFAULT = "https://api.anthropic.com"


class ThinkingCapture:
    """Accumulates thinking deltas for a single API request."""

    def __init__(self, request_id: str):
        self.request_id = request_id
        self.thinking_blocks: list[dict] = []  # Multiple thinking blocks per response
        self._current_block: str = ""
        self._current_index: int = -1
        self._block_count: int = 0
        self.model: str = ""
        self.session_id: str = ""
        self.started_at: str = datetime.now(timezone.utc).isoformat()

    def on_content_block_start(self, index: int, content_block: dict):
        """Called when a new content block starts."""
        if content_block.get("type") == "thinking":
            self._current_index = index
            self._current_block = ""
            self._block_count += 1

    def on_thinking_delta(self, index: int, thinking_text: str):
        """Called for each thinking_delta event."""
        if index == self._current_index:
            self._current_block += thinking_text

    def on_content_block_stop(self, index: int):
        """Called when a content block ends."""
        if index == self._current_index and self._current_block:
            self.thinking_blocks.append({
                "block_index": self._block_count,
                "text": self._current_block,
                "length": len(self._current_block),
            })
            self._current_block = ""
            self._current_index = -1

    def has_thinking(self) -> bool:
        return bool(self.thinking_blocks) or bool(self._current_block)

    def flush(self):
        """Flush any remaining accumulated text (in case block_stop was missed)."""
        if self._current_block:
            self.thinking_blocks.append({
                "block_index": self._block_count,
                "text": self._current_block,
                "length": len(self._current_block),
            })
            self._current_block = ""

    def total_chars(self) -> int:
        return sum(b["length"] for b in self.thinking_blocks)

    def to_dict(self) -> dict:
        return {
            "request_id": self.request_id,
            "model": self.model,
            "session_id": self.session_id,
            "ts": self.started_at,
            "block_count": len(self.thinking_blocks),
            "total_chars": self.total_chars(),
            "blocks": self.thinking_blocks,
        }


def store_thinking(capture: ThinkingCapture):
    """Persist captured thinking blocks."""
    if not capture.has_thinking():
        return

    capture.flush()
    entry = capture.to_dict()

    # 1. Append to JSONL log
    THINKING_LOG.parent.mkdir(parents=True, exist_ok=True)
    with THINKING_LOG.open("a") as f:
        f.write(json.dumps(entry) + "\n")

    total = capture.total_chars()
    blocks = len(capture.thinking_blocks)
    logger.info("Captured %d thinking block(s), %d chars total (model=%s, req=%s)",
                blocks, total, capture.model, capture.request_id[:12])

    # 2. Forward to Sentinel daemon (if running)
    try:
        import urllib.request
        token_path = STATE_DIR / "daemon-token"
        if token_path.exists():
            token = token_path.read_text().strip()
            # Use the existing forward_thinking pattern
            for block in capture.thinking_blocks:
                data = json.dumps({
                    "span_type": "thinking",
                    "thinking_preview": block["text"],
                    "full_length": block["length"],
                    "source": "thinking_proxy",
                    "model": capture.model,
                    "session_id": capture.session_id,
                    "request_id": capture.request_id,
                }).encode()
                req = urllib.request.Request(
                    f"http://127.0.0.1:9100/hook/thinking_capture",
                    data=data,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                try:
                    urllib.request.urlopen(req, timeout=3)
                except Exception:
                    pass  # Daemon forwarding is best-effort
    except Exception:
        pass


async def create_proxy(upstream: str, port: int):
    """Create the aiohttp proxy application."""

    # Persistent httpx client for upstream connections
    client = httpx.AsyncClient(
        base_url=upstream,
        timeout=httpx.Timeout(connect=10.0, read=300.0, write=30.0, pool=10.0),
        limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
    )

    async def handle_streaming(request: web.Request, upstream_url: str,
                               headers: dict, body: bytes) -> web.StreamResponse:
        """Handle SSE streaming requests — the hot path for thinking capture."""
        response = web.StreamResponse(
            status=200,
            headers={"content-type": "text/event-stream", "cache-control": "no-cache"},
        )

        # Extract request metadata
        request_id = f"proxy-{int(time.time() * 1000)}"
        capture = ThinkingCapture(request_id)

        # Parse request body for model info
        try:
            req_body = json.loads(body)
            capture.model = req_body.get("model", "")
            capture.session_id = headers.get("x-session-id", "")
        except (json.JSONDecodeError, AttributeError):
            pass

        await response.prepare(request)

        try:
            async with client.stream(
                "POST", upstream_url,
                content=body,
                headers=headers,
            ) as upstream_resp:
                # Pass through status/headers from upstream
                # (aiohttp already started the response, so we just stream the body)

                buffer = ""
                async for chunk in upstream_resp.aiter_bytes():
                    # Pass through to Claude Code immediately
                    await response.write(chunk)

                    # Parse SSE events from the chunk
                    buffer += chunk.decode("utf-8", errors="replace")
                    while "\n" in buffer:
                        line, buffer = buffer.split("\n", 1)
                        line = line.strip()

                        if not line.startswith("data: ") or line == "data: [DONE]":
                            continue

                        try:
                            data = json.loads(line[6:])
                            event_type = data.get("type", "")

                            if event_type == "content_block_start":
                                cb = data.get("content_block", {})
                                capture.on_content_block_start(
                                    data.get("index", 0), cb
                                )

                            elif event_type == "content_block_delta":
                                delta = data.get("delta", {})
                                if delta.get("type") == "thinking_delta":
                                    capture.on_thinking_delta(
                                        data.get("index", 0),
                                        delta.get("thinking", ""),
                                    )

                            elif event_type == "content_block_stop":
                                capture.on_content_block_stop(
                                    data.get("index", 0)
                                )

                            elif event_type == "message_start":
                                msg = data.get("message", {})
                                if not capture.model:
                                    capture.model = msg.get("model", "")
                                capture.request_id = msg.get("id", capture.request_id)

                        except (json.JSONDecodeError, KeyError, TypeError):
                            pass

        except httpx.ReadTimeout:
            logger.warning("Upstream read timeout for %s", capture.request_id)
        except Exception as e:
            logger.error("Streaming error: %s", e)

        # Store captured thinking after stream completes
        store_thinking(capture)

        await response.write_eof()
        return response

    async def handle_request(request: web.Request) -> web.Response | web.StreamResponse:
        """Main request handler — routes streaming vs non-streaming."""
        upstream_url = request.path
        if request.query_string:
            upstream_url += f"?{request.query_string}"

        # Build upstream headers (strip hop-by-hop headers)
        skip_headers = {"host", "transfer-encoding", "connection", "keep-alive"}
        headers = {
            k: v for k, v in request.headers.items()
            if k.lower() not in skip_headers
        }

        body = await request.read()

        # Check if this is a streaming request
        is_streaming = False
        if body:
            try:
                req_json = json.loads(body)
                is_streaming = req_json.get("stream", False)
            except (json.JSONDecodeError, AttributeError):
                pass

        if is_streaming:
            return await handle_streaming(request, upstream_url, headers, body)

        # Non-streaming: simple proxy passthrough
        try:
            resp = await client.request(
                request.method,
                upstream_url,
                content=body if body else None,
                headers=headers,
            )

            # Build response headers (strip hop-by-hop)
            resp_headers = {
                k: v for k, v in resp.headers.items()
                if k.lower() not in skip_headers
                and k.lower() != "content-encoding"
            }

            return web.Response(
                body=resp.content,
                status=resp.status_code,
                headers=resp_headers,
            )
        except Exception as e:
            logger.error("Proxy error: %s", e)
            return web.Response(text=str(e), status=502)

    # Health check endpoint
    async def health(request: web.Request) -> web.Response:
        stats = {"status": "ok", "upstream": upstream, "port": port}
        # Count captured thinking blocks
        if THINKING_LOG.exists():
            line_count = sum(1 for _ in THINKING_LOG.open())
            stats["thinking_blocks_captured"] = line_count
        return web.json_response(stats)

    # Read captured thinking blocks
    async def get_thinking(request: web.Request) -> web.Response:
        n = int(request.query.get("n", "20"))
        if not THINKING_LOG.exists():
            return web.json_response({"blocks": [], "count": 0})
        lines = THINKING_LOG.read_text().strip().split("\n")
        blocks = [json.loads(l) for l in lines[-n:] if l.strip()]
        return web.json_response({"blocks": blocks, "count": len(blocks)})

    app = web.Application()
    app.router.add_get("/_proxy/health", health)
    app.router.add_get("/_proxy/thinking", get_thinking)
    # Catch-all for API proxy
    app.router.add_route("*", "/{path_info:.*}", handle_request)

    async def on_cleanup(app):
        await client.aclose()

    app.on_cleanup.append(on_cleanup)

    return app


def main():
    parser = argparse.ArgumentParser(description="Thinking Block Interceptor Proxy")
    parser.add_argument("--port", type=int, default=8443,
                        help="Port to listen on (default: 8443)")
    parser.add_argument("--upstream", default=UPSTREAM_DEFAULT,
                        help=f"Upstream API URL (default: {UPSTREAM_DEFAULT})")
    parser.add_argument("--verbose", action="store_true",
                        help="Enable debug logging")
    args = parser.parse_args()

    level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )

    logger.info("Starting thinking proxy on :%d → %s", args.port, args.upstream)
    logger.info("Thinking blocks will be stored at: %s", THINKING_LOG)
    logger.info("")
    logger.info("To use: ANTHROPIC_BASE_URL=http://localhost:%d claude", args.port)
    logger.info("")

    app = asyncio.get_event_loop().run_until_complete(
        create_proxy(args.upstream, args.port)
    )
    web.run_app(app, host="127.0.0.1", port=args.port, print=None)


# --------------------------------------------------------------------------
# Phase 7 — harness gate
#
# This proxy is Claude/Anthropic-only: it intercepts the Anthropic SSE
# message stream to capture `thinking_delta` events. Codex / OpenAI's
# response stream is shaped differently and would need a separate adapter
# (v1+). The proxy is opt-in today (no auto-launch); if a future phase
# wires it into the daemon's lifespan, the launch site MUST gate on
#     os.environ.get("SENTINEL_HARNESS", "claude") == "claude"
# (or `import config; config.HARNESS == "claude"`) so codex harness
# never starts a proxy that can't capture its event format.
# --------------------------------------------------------------------------

if __name__ == "__main__":
    main()
