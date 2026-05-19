"""Cognitive Memory Graph -- 7-layer retrieval system for Sentinel findings.

Replaces flat JSONL context library with a graph-backed memory system:

Layer 0: Storage (SQLite + Pydantic models)
Layer 1: Knowledge Graph (reference/cooccurrence/causal edges)
Layer 2: ACT-R Cognitive Decay (zone-based activation)
Layer 3: Four-Signal Fusion (semantic + BM25 + PageRank + warmth)
Layer 4: Dampening Pipeline (gravity, hub, resolution)
Layer 5: Q-Value Reranking (UCB-Tuned exploration)
Layer 6: Co-Occurrence Learning (NPMI + GloVe + Ebbinghaus)
Layer 7: Stage Meta-Learning (LinUCB contextual bandits)

Section 2 of SPEC_SENTINEL_V3_ARCHITECTURE.md
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import struct
import time
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Optional
from uuid import uuid4

from pydantic import BaseModel, Field

logger = logging.getLogger("sentinel.memory_graph")

# --- Layer 0: Storage Models ---


class MemoryFinding(BaseModel):
    """A finding in the cognitive memory graph. Replaces ContextEntry."""
    id: str = Field(default_factory=lambda: str(uuid4()))
    mode: str = ""
    content: str = ""
    confidence: float = 0.0
    tags: list[str] = Field(default_factory=list)
    entry_type: str = ""  # "observation" | "decision" | "learning" | "adopted" | "speculative"
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_accessed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    access_count: int = 0
    q_value: float = 0.5
    decay_zone: str = "knowledge"  # "core" | "knowledge" | "ephemeral"
    embedding: Optional[list[float]] = None
    source_session: str = ""
    archived_at: Optional[datetime] = None
    wiki_links: list[str] = Field(default_factory=list)

    # Computed fields (not stored, populated on load)
    activation: float = 0.0
    rank_score: float = 0.0


class EdgeType(str, Enum):
    REFERENCE = "reference"
    COOCCURRENCE = "cooccurrence"
    CAUSAL = "causal"


class GraphEdge(BaseModel):
    source_id: str
    target_id: str
    edge_type: EdgeType
    weight: float = 1.0
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    cooccurrence_count: int = 0


class GraphMetrics(BaseModel):
    """Computed graph metrics."""
    pagerank: dict[str, float] = Field(default_factory=dict)
    in_degree: dict[str, int] = Field(default_factory=dict)
    out_degree: dict[str, int] = Field(default_factory=dict)
    betweenness: dict[str, float] = Field(default_factory=dict)
    communities: dict[str, int] = Field(default_factory=dict)
    articulation_points: set[str] = Field(default_factory=set)


class QueryIntent(str, Enum):
    EPISODIC = "episodic"
    PROCEDURAL = "procedural"
    SEMANTIC = "semantic"
    DECISION = "decision"


class MemoryQueryRequest(BaseModel):
    query: str
    intent: QueryIntent = QueryIntent.SEMANTIC
    k: int = 10
    mode_filter: Optional[str] = None
    min_confidence: float = 0.0
    include_archived: bool = False


class MemoryQueryResponse(BaseModel):
    results: list[MemoryFinding] = Field(default_factory=list)
    query_intent: QueryIntent = QueryIntent.SEMANTIC
    stages_run: list[str] = Field(default_factory=list)
    stages_skipped: list[str] = Field(default_factory=list)
    latency_ms: int = 0
    cache_hit: bool = False


# --- Layer 0: SQLite Storage ---

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS findings (
    id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    content TEXT NOT NULL,
    confidence REAL DEFAULT 0.0,
    tags TEXT DEFAULT '[]',
    entry_type TEXT DEFAULT 'observation',
    created_at TEXT NOT NULL,
    last_accessed_at TEXT NOT NULL,
    access_count INTEGER DEFAULT 0,
    q_value REAL DEFAULT 0.5,
    decay_zone TEXT DEFAULT 'knowledge',
    embedding BLOB,
    source_session TEXT DEFAULT '',
    archived_at TEXT
);

CREATE TABLE IF NOT EXISTS edges (
    source_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    edge_type TEXT NOT NULL,
    weight REAL DEFAULT 1.0,
    created_at TEXT NOT NULL,
    cooccurrence_count INTEGER DEFAULT 0,
    PRIMARY KEY (source_id, target_id, edge_type),
    FOREIGN KEY (source_id) REFERENCES findings(id) ON DELETE CASCADE,
    FOREIGN KEY (target_id) REFERENCES findings(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_id);
CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_id);
CREATE INDEX IF NOT EXISTS idx_findings_mode ON findings(mode);
CREATE INDEX IF NOT EXISTS idx_findings_decay ON findings(decay_zone);
"""


class MemoryGraphDB:
    """SQLite-backed memory graph storage."""

    def __init__(self, db_path: Path):
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path))
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # --- Finding CRUD ---

    def upsert_finding(self, finding: MemoryFinding) -> None:
        """Insert or update a finding."""
        embedding_blob = None
        if finding.embedding:
            embedding_blob = struct.pack(f"<{len(finding.embedding)}f", *finding.embedding)

        self._conn.execute("""
            INSERT INTO findings (id, mode, content, confidence, tags, entry_type,
                                  created_at, last_accessed_at, access_count, q_value,
                                  decay_zone, embedding, source_session, archived_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                content=excluded.content, confidence=excluded.confidence,
                tags=excluded.tags, last_accessed_at=excluded.last_accessed_at,
                access_count=excluded.access_count, q_value=excluded.q_value,
                decay_zone=excluded.decay_zone, embedding=excluded.embedding,
                archived_at=excluded.archived_at
        """, (
            finding.id, finding.mode, finding.content, finding.confidence,
            json.dumps(finding.tags), finding.entry_type,
            finding.created_at.isoformat(), finding.last_accessed_at.isoformat(),
            finding.access_count, finding.q_value, finding.decay_zone,
            embedding_blob, finding.source_session,
            finding.archived_at.isoformat() if finding.archived_at else None,
        ))
        self._conn.commit()

    def get_finding(self, finding_id: str) -> Optional[MemoryFinding]:
        row = self._conn.execute(
            "SELECT * FROM findings WHERE id = ?", (finding_id,)
        ).fetchone()
        if not row:
            return None
        return self._row_to_finding(row)

    def list_findings(self, mode: Optional[str] = None,
                      include_archived: bool = False,
                      min_confidence: float = 0.0) -> list[MemoryFinding]:
        query = "SELECT * FROM findings WHERE confidence >= ?"
        params: list = [min_confidence]
        if mode:
            query += " AND mode = ?"
            params.append(mode)
        if not include_archived:
            query += " AND archived_at IS NULL"
        query += " ORDER BY last_accessed_at DESC"

        rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_finding(r) for r in rows]

    def delete_finding(self, finding_id: str) -> None:
        self._conn.execute("DELETE FROM findings WHERE id = ?", (finding_id,))
        self._conn.commit()

    def count(self, mode: Optional[str] = None) -> int:
        if mode:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM findings WHERE mode = ? AND archived_at IS NULL",
                (mode,)
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM findings WHERE archived_at IS NULL"
            ).fetchone()
        return row[0] if row else 0

    def _row_to_finding(self, row) -> MemoryFinding:
        """Convert SQLite row to MemoryFinding."""
        columns = [desc[0] for desc in self._conn.execute("SELECT * FROM findings LIMIT 0").description]
        data = dict(zip(columns, row))

        embedding = None
        if data.get("embedding"):
            blob = data["embedding"]
            n_floats = len(blob) // 4
            embedding = list(struct.unpack(f"<{n_floats}f", blob))

        tags = json.loads(data.get("tags", "[]"))

        return MemoryFinding(
            id=data["id"],
            mode=data["mode"],
            content=data["content"],
            confidence=data.get("confidence", 0.0),
            tags=tags,
            entry_type=data.get("entry_type", "observation"),
            created_at=datetime.fromisoformat(data["created_at"]),
            last_accessed_at=datetime.fromisoformat(data["last_accessed_at"]),
            access_count=data.get("access_count", 0),
            q_value=data.get("q_value", 0.5),
            decay_zone=data.get("decay_zone", "knowledge"),
            embedding=embedding,
            source_session=data.get("source_session", ""),
            archived_at=datetime.fromisoformat(data["archived_at"]) if data.get("archived_at") else None,
        )

    # --- Edge CRUD ---

    def upsert_edge(self, edge: GraphEdge) -> None:
        self._conn.execute("""
            INSERT INTO edges (source_id, target_id, edge_type, weight, created_at, cooccurrence_count)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_id, target_id, edge_type) DO UPDATE SET
                weight=excluded.weight, cooccurrence_count=excluded.cooccurrence_count
        """, (
            edge.source_id, edge.target_id, edge.edge_type.value,
            edge.weight, edge.created_at.isoformat(), edge.cooccurrence_count,
        ))
        self._conn.commit()

    def get_edges(self, finding_id: str) -> list[GraphEdge]:
        rows = self._conn.execute(
            "SELECT * FROM edges WHERE source_id = ? OR target_id = ?",
            (finding_id, finding_id)
        ).fetchall()
        return [self._row_to_edge(r) for r in rows]

    def get_all_edges(self) -> list[GraphEdge]:
        rows = self._conn.execute("SELECT * FROM edges").fetchall()
        return [self._row_to_edge(r) for r in rows]

    def _row_to_edge(self, row) -> GraphEdge:
        columns = [desc[0] for desc in self._conn.execute("SELECT * FROM edges LIMIT 0").description]
        data = dict(zip(columns, row))
        return GraphEdge(
            source_id=data["source_id"],
            target_id=data["target_id"],
            edge_type=EdgeType(data["edge_type"]),
            weight=data.get("weight", 1.0),
            created_at=datetime.fromisoformat(data["created_at"]),
            cooccurrence_count=data.get("cooccurrence_count", 0),
        )

    # --- Access tracking ---

    def record_access(self, finding_id: str) -> None:
        """Record an access (retrieval) of a finding."""
        now = datetime.now(timezone.utc).isoformat()
        self._conn.execute("""
            UPDATE findings SET access_count = access_count + 1,
                               last_accessed_at = ?
            WHERE id = ?
        """, (now, finding_id))
        self._conn.commit()

    def update_q_value(self, finding_id: str, new_q: float) -> None:
        self._conn.execute(
            "UPDATE findings SET q_value = ? WHERE id = ?",
            (max(0.0, min(1.0, new_q)), finding_id)
        )
        self._conn.commit()


# --- Layer 2: ACT-R Cognitive Decay ---

DECAY_RATES = {"core": 0.1, "knowledge": 1.0, "ephemeral": 3.0}


def compute_activation(finding: MemoryFinding, current_time: Optional[datetime] = None) -> float:
    """Base-level activation: B_i = ln(sum(t_j^-d)) where d = 0.5 * zone_rate."""
    if current_time is None:
        current_time = datetime.now(timezone.utc)

    d = 0.5 * DECAY_RATES.get(finding.decay_zone, 1.0)
    t_last = max(1.0, (current_time - finding.last_accessed_at).total_seconds())
    n = max(1, finding.access_count)
    total = sum((t_last * (i / n)) ** (-d) for i in range(1, n + 1))
    return math.log(max(1e-10, total))


def spreading_activation(
    seed_ids: list[str],
    edges: list[GraphEdge],
    findings: dict[str, MemoryFinding],
    alpha: float = 0.45,
    iterations: int = 20,
) -> dict[str, float]:
    """Spreading activation along graph edges with damping (Personalized PageRank)."""
    # Build adjacency
    adj: dict[str, list[tuple[str, float]]] = {}
    for e in edges:
        adj.setdefault(e.source_id, []).append((e.target_id, e.weight))
        adj.setdefault(e.target_id, []).append((e.source_id, e.weight))

    all_ids = set(findings.keys())
    n = len(all_ids)
    if n == 0:
        return {}

    # Initialize: seeds get 1/len(seeds), others get 0
    scores: dict[str, float] = {fid: 0.0 for fid in all_ids}
    seed_score = 1.0 / max(1, len(seed_ids))
    for sid in seed_ids:
        if sid in scores:
            scores[sid] = seed_score

    for _ in range(iterations):
        new_scores: dict[str, float] = {fid: 0.0 for fid in all_ids}
        for fid in all_ids:
            neighbors = adj.get(fid, [])
            if not neighbors:
                continue
            total_weight = sum(w for _, w in neighbors)
            for neighbor, weight in neighbors:
                if neighbor in new_scores:
                    new_scores[neighbor] += (1 - alpha) * scores[fid] * (weight / max(total_weight, 1e-10))

        # Teleport back to seeds
        for fid in all_ids:
            teleport = alpha * (seed_score if fid in seed_ids else 0.0)
            new_scores[fid] += teleport

        scores = new_scores

    return scores


def prune_candidates(
    findings: list[MemoryFinding],
    articulation_points: set[str],
    activation_threshold: float = -5.0,
) -> list[str]:
    """Returns finding IDs below activation threshold that are NOT articulation points."""
    return [
        f.id for f in findings
        if f.activation < activation_threshold
        and f.id not in articulation_points
    ]


# --- Layer 3: Four-Signal Fusion ---

INTENT_WEIGHTS: dict[QueryIntent, dict[str, float]] = {
    QueryIntent.EPISODIC:    {"semantic": 0.2, "bm25": 0.2, "pagerank": 0.1, "warmth": 0.5},
    QueryIntent.PROCEDURAL:  {"semantic": 0.2, "bm25": 0.4, "pagerank": 0.2, "warmth": 0.2},
    QueryIntent.SEMANTIC:    {"semantic": 0.5, "bm25": 0.2, "pagerank": 0.2, "warmth": 0.1},
    QueryIntent.DECISION:    {"semantic": 0.2, "bm25": 0.1, "pagerank": 0.5, "warmth": 0.2},
}


def _bm25_score(query_terms: list[str], content: str, k1: float = 1.5, b: float = 0.75,
                avg_dl: float = 100.0) -> float:
    """Simple BM25 scoring."""
    words = content.lower().split()
    dl = len(words)
    word_freq: dict[str, int] = {}
    for w in words:
        word_freq[w] = word_freq.get(w, 0) + 1

    score = 0.0
    for term in query_terms:
        tf = word_freq.get(term.lower(), 0)
        if tf > 0:
            idf = 1.0  # Simplified: assume all terms have equal IDF
            numerator = tf * (k1 + 1)
            denominator = tf + k1 * (1 - b + b * dl / avg_dl)
            score += idf * numerator / denominator
    return score


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    """Cosine similarity between two vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def four_signal_fusion(
    query: str,
    query_embedding: Optional[list[float]],
    intent: QueryIntent,
    findings: list[MemoryFinding],
    graph_metrics: GraphMetrics,
    recent_accessed_ids: list[str],
    k: int = 60,
) -> list[tuple[str, float]]:
    """Score-weighted Reciprocal Rank Fusion across 4 signals."""
    weights = INTENT_WEIGHTS[intent]
    query_terms = query.lower().split()

    # Signal 1: Semantic (cosine similarity on embeddings)
    semantic_ranked: list[tuple[str, float]] = []
    if query_embedding:
        for f in findings:
            if f.embedding:
                sim = _cosine_similarity(query_embedding, f.embedding)
                semantic_ranked.append((f.id, sim))
    semantic_ranked.sort(key=lambda x: x[1], reverse=True)

    # Signal 2: BM25
    avg_dl = sum(len(f.content.split()) for f in findings) / max(len(findings), 1)
    bm25_ranked = [(f.id, _bm25_score(query_terms, f.content, avg_dl=avg_dl)) for f in findings]
    bm25_ranked.sort(key=lambda x: x[1], reverse=True)

    # Signal 3: Personalized PageRank
    pr_ranked = [(fid, score) for fid, score in graph_metrics.pagerank.items()]
    pr_ranked.sort(key=lambda x: x[1], reverse=True)

    # Signal 4: Associative warmth (spreading activation from recent)
    warmth_ranked: list[tuple[str, float]] = []
    for f in findings:
        warmth = 1.0 if f.id in recent_accessed_ids else 0.0
        warmth += f.activation * 0.1  # Scaled base-level activation
        warmth_ranked.append((f.id, warmth))
    warmth_ranked.sort(key=lambda x: x[1], reverse=True)

    # RRF fusion: score = sum_s(w_s / (k + rank_s))
    fused_scores: dict[str, float] = {}
    for signal_name, ranked in [
        ("semantic", semantic_ranked),
        ("bm25", bm25_ranked),
        ("pagerank", pr_ranked),
        ("warmth", warmth_ranked),
    ]:
        w = weights.get(signal_name, 0.0)
        for rank, (fid, _score) in enumerate(ranked):
            fused_scores[fid] = fused_scores.get(fid, 0.0) + w / (k + rank)

    result = sorted(fused_scores.items(), key=lambda x: x[1], reverse=True)
    return result


# --- Layer 4: Dampening Pipeline ---

def apply_dampening(
    ranked: list[tuple[str, float]],
    findings: dict[str, MemoryFinding],
    query_terms: set[str],
    graph_metrics: GraphMetrics,
) -> list[tuple[str, float]]:
    """Three-stage dampening pipeline."""
    result = []

    # Compute P90 in-degree for hub dampening
    degrees = list(graph_metrics.in_degree.values())
    p90_degree = sorted(degrees)[int(len(degrees) * 0.9)] if degrees else 10

    for fid, score in ranked:
        finding = findings.get(fid)
        if not finding:
            result.append((fid, score))
            continue

        dampened = score

        # Stage 1: Gravity dampening
        content_words = set(finding.content.lower().split())
        term_overlap = len(query_terms & content_words)
        if term_overlap == 0 and score > 0:
            dampened *= 0.5

        # Stage 2: Hub dampening
        in_deg = graph_metrics.in_degree.get(fid, 0)
        if in_deg > p90_degree and p90_degree > 0:
            dampened *= 1.0 / (1.0 + math.log(in_deg / p90_degree))

        # Stage 3: Resolution boost
        actionable_types = {"adopted", "decision", "learning"}
        if finding.entry_type in actionable_types:
            dampened *= 1.3

        result.append((fid, dampened))

    result.sort(key=lambda x: x[1], reverse=True)
    return result


# --- Layer 5: Q-Value Reranking ---

REWARD_SIGNALS = {
    "adoption": 1.0,
    "tool_follow_up": 0.5,
    "cross_reference": 0.6,
    "cross_query_surface": 0.4,
    "top3_no_action": -0.15,
}

Q_ALPHA = 0.1
UCB_C = 1.414
EXPOSURE_BETA = 0.5
CUMULATIVE_BIAS_MAX = 3.0
CUMULATIVE_BIAS_COMPRESS = 0.3


def update_q_value(finding: MemoryFinding, reward: float) -> float:
    """Update Q-value with exponential moving average."""
    q_new = finding.q_value + Q_ALPHA * (reward - finding.q_value)
    return max(0.0, min(1.0, q_new))


def ucb_tuned_score(
    finding: MemoryFinding,
    total_queries: int,
) -> float:
    """UCB-Tuned exploration bonus with exposure correction."""
    n_i = max(1, finding.access_count)
    n_total = max(1, total_queries)

    # Variance approximation from Q-value distance to 0.5
    variance = (finding.q_value - 0.5) ** 2

    # UCB exploration term
    exploration = UCB_C * math.sqrt(
        math.log(n_total) / n_i
    ) * math.sqrt(variance + math.sqrt(2 * math.log(n_total) / n_i))

    # Exposure-aware correction
    exposure_ratio = n_i / n_total
    corrected_q = finding.q_value * (1 - EXPOSURE_BETA * exposure_ratio)

    score = corrected_q + exploration

    # Cumulative bias cap
    if score > CUMULATIVE_BIAS_MAX:
        score = CUMULATIVE_BIAS_MAX + CUMULATIVE_BIAS_COMPRESS * (score - CUMULATIVE_BIAS_MAX)

    return score


# --- Layer 6: Co-Occurrence Learning ---

def update_cooccurrence(
    edge: GraphEdge,
    x_max: int = 100,
    alpha_glove: float = 0.75,
    decay_rate: float = 0.05,
) -> float:
    """Update co-occurrence edge weight with NPMI + GloVe + Ebbinghaus."""
    count = edge.cooccurrence_count + 1

    # GloVe power-law scaling
    glove_factor = (count / x_max) ** alpha_glove if count < x_max else 1.0

    # Ebbinghaus decay since last co-occurrence
    time_since = max(1.0, (datetime.now(timezone.utc) - edge.created_at).total_seconds())
    ebbinghaus = math.exp(-decay_rate * time_since / 3600)  # Hourly decay

    # Combined weight
    weight = glove_factor * (1.0 + 0.5 * ebbinghaus)

    return min(weight, 5.0)  # Cap at 5.0


# --- Layer 7: Stage Meta-Learning ---

class StageDecision(str, Enum):
    RUN = "run"
    SKIP = "skip"
    ABSTAIN = "abstain"


class PipelineStage(str, Enum):
    BM25 = "bm25"
    PAGERANK = "pagerank"
    WARMTH = "warmth"
    HUB_DAMPENING = "hub_dampening"
    Q_RERANKING = "q_reranking"
    COOCCURRENCE_PPR = "cooccurrence_ppr"


ESSENTIAL_STAGES = {PipelineStage.BM25, PipelineStage.PAGERANK}


class StageMetaLearner:
    """LinUCB contextual bandit per retrieval pipeline stage."""

    def __init__(self, feature_dim: int = 8, lambda_reg: float = 1.0):
        self._feature_dim = feature_dim
        self._lambda_reg = lambda_reg
        self.query_count: int = 0

        # Per-stage LinUCB parameters: A (d×d matrix), b (d-vector)
        self.A: dict[str, list[list[float]]] = {}
        self.b: dict[str, list[float]] = {}
        for stage in PipelineStage:
            self.A[stage.value] = [
                [lambda_reg if i == j else 0.0 for j in range(feature_dim)]
                for i in range(feature_dim)
            ]
            self.b[stage.value] = [0.0] * feature_dim

    def decide(self, stage: PipelineStage, features: list[float]) -> StageDecision:
        """Decide whether to run this stage."""
        if stage in ESSENTIAL_STAGES:
            return StageDecision.RUN
        if self.query_count < 50:
            return StageDecision.RUN

        # LinUCB: theta = A^{-1} * b, UCB = theta^T * x + alpha * sqrt(x^T * A^{-1} * x)
        try:
            A_mat = self.A[stage.value]
            b_vec = self.b[stage.value]
            # Simple approximation: use diagonal of A for inverse
            theta = [b_vec[i] / max(A_mat[i][i], 1e-10) for i in range(self._feature_dim)]
            predicted = sum(t * f for t, f in zip(theta, features))
            # Exploration term
            exploration = sum(f * f / max(A_mat[i][i], 1e-10) for i, f in enumerate(features))
            ucb = predicted + 1.414 * math.sqrt(exploration)
            return StageDecision.RUN if ucb > 0.0 else StageDecision.SKIP
        except Exception:
            return StageDecision.RUN

    def update(self, stage: PipelineStage, features: list[float], reward: float) -> None:
        """Update LinUCB model: A += x*x^T, b += reward*x."""
        self.query_count += 1
        A_mat = self.A[stage.value]
        b_vec = self.b[stage.value]

        for i in range(self._feature_dim):
            b_vec[i] += reward * features[i]
            for j in range(self._feature_dim):
                A_mat[i][j] += features[i] * features[j]


# --- Unified Query API ---

class CognitiveMemoryGraph:
    """Top-level API combining all 7 layers."""

    def __init__(self, state_dir: Path):
        self._db = MemoryGraphDB(state_dir / "memory_graph.db")
        self._meta_learner = StageMetaLearner()
        self._total_queries = 0

    def query(self, request: MemoryQueryRequest) -> MemoryQueryResponse:
        """Run the full 7-layer pipeline."""
        start = time.time()
        stages_run = []
        stages_skipped = []

        findings = self._db.list_findings(
            mode=request.mode_filter,
            include_archived=request.include_archived,
            min_confidence=request.min_confidence,
        )

        if not findings:
            return MemoryQueryResponse(latency_ms=int((time.time() - start) * 1000))

        findings_dict = {f.id: f for f in findings}
        now = datetime.now(timezone.utc)

        # Layer 2: Compute activations
        for f in findings:
            f.activation = compute_activation(f, now)

        # Layer 1: Get graph data
        edges = self._db.get_all_edges()
        metrics = self._compute_metrics(findings_dict, edges)

        # Layer 3: Four-signal fusion
        features = [0.0] * 8  # Placeholder feature vector
        ranked = four_signal_fusion(
            query=request.query,
            query_embedding=None,  # Embeddings computed externally if available
            intent=request.intent,
            findings=findings,
            graph_metrics=metrics,
            recent_accessed_ids=[f.id for f in sorted(findings, key=lambda x: x.last_accessed_at, reverse=True)[:10]],
        )
        stages_run.append("fusion")

        # Layer 4: Dampening
        stage_decision = self._meta_learner.decide(PipelineStage.HUB_DAMPENING, features)
        if stage_decision == StageDecision.RUN:
            query_terms = set(request.query.lower().split())
            ranked = apply_dampening(ranked, findings_dict, query_terms, metrics)
            stages_run.append("dampening")
        else:
            stages_skipped.append("dampening")

        # Layer 5: Q-value reranking
        stage_decision = self._meta_learner.decide(PipelineStage.Q_RERANKING, features)
        if stage_decision == StageDecision.RUN:
            self._total_queries += 1
            q_ranked = []
            for fid, score in ranked:
                f = findings_dict.get(fid)
                if f:
                    ucb = ucb_tuned_score(f, self._total_queries)
                    q_ranked.append((fid, score * 0.7 + ucb * 0.3))
                else:
                    q_ranked.append((fid, score))
            ranked = sorted(q_ranked, key=lambda x: x[1], reverse=True)
            stages_run.append("q_reranking")
        else:
            stages_skipped.append("q_reranking")

        # Record access for top results
        top_ids = [fid for fid, _ in ranked[:request.k]]
        for fid in top_ids:
            self._db.record_access(fid)

        # Build results
        results = []
        for fid, score in ranked[:request.k]:
            f = findings_dict.get(fid)
            if f:
                f.rank_score = score
                results.append(f)

        latency_ms = int((time.time() - start) * 1000)
        return MemoryQueryResponse(
            results=results,
            query_intent=request.intent,
            stages_run=stages_run,
            stages_skipped=stages_skipped,
            latency_ms=latency_ms,
        )

    def add_finding(self, finding: MemoryFinding) -> None:
        self._db.upsert_finding(finding)

    def add_edge(self, edge: GraphEdge) -> None:
        self._db.upsert_edge(edge)

    def record_cooccurrence(self, id_a: str, id_b: str) -> None:
        """Record co-occurrence of two findings."""
        existing_edges = self._db.get_edges(id_a)
        existing = None
        for e in existing_edges:
            if (e.source_id == id_a and e.target_id == id_b
                    and e.edge_type == EdgeType.COOCCURRENCE):
                existing = e
                break

        if existing:
            existing.cooccurrence_count += 1
            existing.weight = update_cooccurrence(existing)
            self._db.upsert_edge(existing)
        else:
            edge = GraphEdge(
                source_id=id_a,
                target_id=id_b,
                edge_type=EdgeType.COOCCURRENCE,
                weight=1.0,
                cooccurrence_count=1,
            )
            self._db.upsert_edge(edge)

    def reward_finding(self, finding_id: str, reward_type: str) -> None:
        """Apply reward signal to a finding's Q-value."""
        reward = REWARD_SIGNALS.get(reward_type, 0.0)
        finding = self._db.get_finding(finding_id)
        if finding:
            new_q = update_q_value(finding, reward)
            self._db.update_q_value(finding_id, new_q)

    def prune(self, activation_threshold: float = -5.0) -> list[str]:
        """Prune low-activation non-structural findings."""
        findings = self._db.list_findings()
        now = datetime.now(timezone.utc)
        for f in findings:
            f.activation = compute_activation(f, now)

        edges = self._db.get_all_edges()
        metrics = self._compute_metrics({f.id: f for f in findings}, edges)

        prunable = prune_candidates(findings, metrics.articulation_points, activation_threshold)
        for fid in prunable:
            self._db.delete_finding(fid)
        return prunable

    def _compute_metrics(self, findings: dict[str, MemoryFinding],
                         edges: list[GraphEdge]) -> GraphMetrics:
        """Compute graph metrics."""
        in_degree: dict[str, int] = {fid: 0 for fid in findings}
        out_degree: dict[str, int] = {fid: 0 for fid in findings}

        for e in edges:
            if e.target_id in in_degree:
                in_degree[e.target_id] += 1
            if e.source_id in out_degree:
                out_degree[e.source_id] += 1

        # Simple PageRank approximation
        pr = spreading_activation(
            seed_ids=list(findings.keys())[:5],
            edges=edges,
            findings=findings,
            alpha=0.45,
            iterations=10,
        )

        # Articulation points: simplified — nodes with high betweenness
        # (full Tarjan's is expensive; approximate with degree-based heuristic)
        art_points: set[str] = set()
        for fid in findings:
            if in_degree.get(fid, 0) >= 3 and out_degree.get(fid, 0) >= 2:
                art_points.add(fid)

        return GraphMetrics(
            pagerank=pr,
            in_degree=in_degree,
            out_degree=out_degree,
            articulation_points=art_points,
        )

    def close(self) -> None:
        self._db.close()

    def stats(self) -> dict:
        return {
            "total_findings": self._db.count(),
            "total_queries": self._total_queries,
            "meta_learner_queries": self._meta_learner.query_count,
        }


# --- Migration Helper ---

def migrate_context_entry(entry_dict: dict) -> MemoryFinding:
    """Convert legacy ContextEntry dict to MemoryFinding."""
    return MemoryFinding(
        id=entry_dict.get("entry_id", str(uuid4())),
        mode=entry_dict.get("mode", ""),
        content=entry_dict.get("content", ""),
        confidence=entry_dict.get("confidence", 0.0),
        tags=entry_dict.get("tags", []),
        entry_type=entry_dict.get("entry_type", "observation"),
        created_at=datetime.fromisoformat(entry_dict["ts"]) if entry_dict.get("ts") else datetime.now(timezone.utc),
        last_accessed_at=datetime.fromisoformat(entry_dict["ts"]) if entry_dict.get("ts") else datetime.now(timezone.utc),
        q_value=0.5,
        decay_zone="knowledge",
        source_session=entry_dict.get("source_session", ""),
        archived_at=datetime.fromisoformat(entry_dict["archived_at"]) if entry_dict.get("archived_at") else None,
    )
