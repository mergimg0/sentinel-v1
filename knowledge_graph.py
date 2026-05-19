"""Cross-meeting knowledge graph (Novelty 7E).

Evolving graph from claims + contradictions across meetings.
Nodes: claims. Edges: supports, contradicts, relates.
Capped at 300 nodes with connectivity-weighted recency eviction (OT E5).
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import config

logger = logging.getLogger("sentinel")


class MeetingKnowledgeGraph:
    """Evolving knowledge graph from meeting claims and contradictions."""

    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self.graph_path = state_dir / "knowledge_graph.json"

    def add_claim(
        self, claim_text: str, speaker_id: str, meeting: str, confidence: float
    ) -> str:
        """Add claim node, connect to related existing nodes. Returns node_id."""
        graph = self._load_graph()
        node_id = f"claim-{uuid4().hex[:8]}"
        keywords = self._extract_keywords(claim_text)

        node = {
            "id": node_id,
            "type": "claim",
            "text": claim_text[:200],
            "speaker_id": speaker_id,
            "meeting": meeting,
            "confidence": confidence,
            "keywords": keywords,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "last_referenced": datetime.now(timezone.utc).isoformat(),
            "edge_count": 0,
        }

        # Find related nodes by keyword overlap
        for existing in graph["nodes"]:
            existing_kw = set(existing.get("keywords", []))
            overlap = set(keywords) & existing_kw
            if len(overlap) >= 2:
                graph["links"].append({
                    "source": node_id,
                    "target": existing["id"],
                    "type": "relates",
                    "weight": len(overlap),
                })
                node["edge_count"] += 1
                existing["edge_count"] = existing.get("edge_count", 0) + 1
                existing["last_referenced"] = datetime.now(timezone.utc).isoformat()

        graph["nodes"].append(node)
        self._evict_if_needed(graph)
        self._save_graph(graph)
        return node_id

    def add_contradiction(
        self, contra_text: str, target_claim_id: str, meeting: str
    ) -> None:
        """Add contradiction edge."""
        graph = self._load_graph()
        contra_id = f"contra-{uuid4().hex[:8]}"

        graph["links"].append({
            "source": contra_id,
            "target": target_claim_id,
            "type": "contradicts",
            "text": contra_text[:200],
            "meeting": meeting,
        })

        # Update target's reference time and edge count
        for node in graph["nodes"]:
            if node["id"] == target_claim_id:
                node["last_referenced"] = datetime.now(timezone.utc).isoformat()
                node["edge_count"] = node.get("edge_count", 0) + 1
                break

        self._save_graph(graph)

    def add_verification(
        self, finding_text: str, target_claim_id: str, confidence: float
    ) -> None:
        """Add supports edge."""
        graph = self._load_graph()

        graph["links"].append({
            "source": f"verify-{uuid4().hex[:8]}",
            "target": target_claim_id,
            "type": "supports",
            "text": finding_text[:200],
            "confidence": confidence,
        })

        for node in graph["nodes"]:
            if node["id"] == target_claim_id:
                node["last_referenced"] = datetime.now(timezone.utc).isoformat()
                node["edge_count"] = node.get("edge_count", 0) + 1
                break

        self._save_graph(graph)

    def query_unresolved(self) -> list[dict]:
        """Return claims with no supports or contradicts edges."""
        graph = self._load_graph()
        resolved_ids = set()
        for link in graph["links"]:
            if link["type"] in ("supports", "contradicts"):
                resolved_ids.add(link["target"])

        return [
            n for n in graph["nodes"]
            if n["type"] == "claim" and n["id"] not in resolved_ids
        ]

    def query_hotspots(self) -> list[dict]:
        """Return nodes with high edge density (frequently discussed)."""
        graph = self._load_graph()
        return sorted(
            graph["nodes"],
            key=lambda n: n.get("edge_count", 0),
            reverse=True,
        )[:10]

    def export_for_d3(self) -> dict:
        """Export graph as D3-compatible JSON: {nodes: [], links: []}."""
        return self._load_graph()

    def _evict_if_needed(self, graph: dict) -> None:
        """OT E5: Connectivity-weighted recency eviction at 300-node cap.

        Score: edge_count × recency_factor (well-connected recent nodes retained).
        Removes bottom 10% batch when over cap.
        """
        max_nodes = config.KNOWLEDGE_GRAPH_MAX_NODES
        if len(graph["nodes"]) <= max_nodes:
            return

        now = datetime.now(timezone.utc).timestamp()
        for node in graph["nodes"]:
            try:
                ref_ts = datetime.fromisoformat(
                    node.get("last_referenced", "").replace("Z", "+00:00")
                ).timestamp()
                age_hours = (now - ref_ts) / 3600
                recency = 1.0 / (1.0 + age_hours / 24)  # decay over days
            except (ValueError, TypeError):
                recency = 0.1
            node["_eviction_score"] = node.get("edge_count", 0) * recency

        graph["nodes"].sort(key=lambda n: n.get("_eviction_score", 0))
        n_remove = max(1, len(graph["nodes"]) // 10)
        removed_ids = {n["id"] for n in graph["nodes"][:n_remove]}
        graph["nodes"] = graph["nodes"][n_remove:]

        # Remove edges referencing evicted nodes
        graph["links"] = [
            l for l in graph["links"]
            if l.get("source") not in removed_ids and l.get("target") not in removed_ids
        ]

        # Clean up temp field
        for node in graph["nodes"]:
            node.pop("_eviction_score", None)

    def _extract_keywords(self, text: str) -> list[str]:
        words = re.findall(r'\b[a-zA-Z]{4,}\b', text.lower())
        stopwords = {"this", "that", "with", "from", "have", "been", "should",
                     "would", "could", "also", "just", "more", "some", "than",
                     "them", "they", "their", "about", "into", "when", "what"}
        return list(set(w for w in words if w not in stopwords))[:15]

    def _load_graph(self) -> dict:
        if not self.graph_path.exists():
            return {"nodes": [], "links": []}
        try:
            data = json.loads(self.graph_path.read_text())
            if isinstance(data, dict) and "nodes" in data:
                return data
        except (ValueError, json.JSONDecodeError):
            pass
        return {"nodes": [], "links": []}

    def _save_graph(self, graph: dict) -> None:
        self.graph_path.parent.mkdir(parents=True, exist_ok=True)
        self.graph_path.write_text(json.dumps(graph, indent=2))
