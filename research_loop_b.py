"""B-mode: Research Scout / Feed Harvester.

Lightweight feed monitor that polls ArXiv, PubMed, ClinicalTrials.gov,
Europe PMC, GitHub, and local files every 4 hours. Zero Claude workers
for fetching. Single batched Haiku CLI call for relevance scoring.
Writes structured JSONL to .research/inbox/b/.

6-phase cycle:
  1. HEALTH   — daemon alive, disk space, kill switch
  2. HARVEST  — poll 6 feed sources (HTTP only)
  3. SCORE    — batch Haiku relevance scoring (1 CLI call)
  4. DEDUP    — cross-cycle hash dedup
  5. STORE    — atomic JSONL write
  6. MAINTAIN — prune dedup index, clean old files, rotate logs
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import time
import ssl
import urllib.error
import urllib.parse
import urllib.request
from defusedxml import ElementTree as ET

# SSL context — prefer certifi if available (macOS system Python may lack certs)
try:
    import certifi
    _SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    _SSL_CTX = ssl.create_default_context()
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import config
from autonomous_loop import PhaseCircuitBreaker

logger = logging.getLogger("sentinel.research_b")

# Stopwords for keyword extraction
_STOPWORDS = frozenset({
    "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "from", "is", "are", "was", "were", "be", "been",
    "being", "have", "has", "had", "do", "does", "did", "will", "would",
    "could", "should", "may", "might", "shall", "can", "this", "that",
    "these", "those", "it", "its", "as", "not", "no", "we", "our", "their",
    "than", "between", "through", "during", "before", "after", "above",
    "below", "each", "all", "both", "other", "such", "into", "over",
    "under", "also", "more", "most", "very", "using", "via", "based",
})

JSONL_MAX_SIZE_MB = 10


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# === Shared helper ===


def _make_inbox_item(
    source: str,
    url: str,
    title: str,
    abstract: str,
    published: str,
    authors: list[str] | None = None,
    dedup_key: str = "",
    seq: int = 0,
) -> dict:
    """Construct a schema-conformant inbox item with deterministic ID and hash."""
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    item_id = f"b-{today}-{source}-{seq:03d}"

    # SHA256 corpus hash from title + abstract
    hash_input = (title + (abstract or "")).encode("utf-8")
    corpus_hash = f"sha256:{hashlib.sha256(hash_input).hexdigest()}"

    # Keyword extraction: title words minus stopwords, deduped
    raw_words = re.findall(r"[a-zA-Z0-9\-]{3,}", title)
    keywords = list(dict.fromkeys(
        w.lower() for w in raw_words if w.lower() not in _STOPWORDS
    ))[:15]

    return {
        "id": item_id,
        "source": source,
        "url": url,
        "title": title.strip(),
        "authors": authors or [],
        "abstract": (abstract or "")[:2000],
        "published": published,
        "harvested_at": _now_iso(),
        "relevance_score": 1,  # Set by scoring phase; default pass-through
        "relevance_reason": "",
        "keywords": keywords,
        "corpus_hash": corpus_hash,
        "dedup_key": dedup_key or f"{source}:{url}",
    }


# === Deduplication Index ===


class DeduplicationIndex:
    """Cross-cycle hash set. Prevents re-harvesting known items."""

    def __init__(self, path: Path):
        self.path = path
        self._index: dict = {"hashes": {}, "dedup_keys": {}}
        if self.path.exists():
            try:
                self._index = json.loads(self.path.read_text())
            except (json.JSONDecodeError, OSError):
                logger.warning("Dedup index corrupted — starting fresh")

    def is_duplicate(self, item: dict) -> bool:
        return (item["corpus_hash"] in self._index["hashes"] or
                item["dedup_key"] in self._index["dedup_keys"])

    def register(self, item: dict):
        now = _now_iso()
        self._index["hashes"][item["corpus_hash"]] = now
        self._index["dedup_keys"][item["dedup_key"]] = now

    def prune(self, retention_days: int = 90):
        """Remove entries older than retention_days."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
        self._index["hashes"] = {
            k: v for k, v in self._index["hashes"].items() if v > cutoff
        }
        self._index["dedup_keys"] = {
            k: v for k, v in self._index["dedup_keys"].items() if v > cutoff
        }

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self._index, indent=2))

    @property
    def size(self) -> int:
        return len(self._index["hashes"])


# === ResearchScout ===


class ResearchScout:
    """B-mode: lightweight feed harvester."""

    def __init__(self, project_path: str):
        self.project_path = Path(project_path)
        self.pid = config.project_id(str(project_path))
        self.interval = config.RESEARCH_B_INTERVAL_HOURS * 3600

        # Paths
        self.inbox_dir = self.project_path / ".research" / "inbox" / "b"
        self.dedup_path = self.project_path / ".research" / "dedup_index.json"
        self.cycle_log_path = self.project_path / ".research" / "research_cycles_b.jsonl"

        # Ensure directories
        self.inbox_dir.mkdir(parents=True, exist_ok=True)

        # Dedup index
        self.dedup = DeduplicationIndex(self.dedup_path)

        # Circuit breakers per source
        self.breakers: dict[str, PhaseCircuitBreaker] = {
            source: PhaseCircuitBreaker(max_failures=3, cooldown=300)
            for source in ["arxiv", "pubmed", "clinicaltrials", "europepmc",
                           "biorxiv", "medrxiv",
                           "github", "local", "score", "store"]
        }

        # Daemon connection
        self._port = config.DAEMON_PORT
        self._token = self._read_daemon_token()

        self.cycle_count = 0
        self._seq_counter = 0  # Per-cycle item sequence number

    # === MAIN LOOP ===

    async def run_forever(self):
        """Main loop. Runs until killed."""
        logger.info("Research Scout (B-mode) started for %s (interval=%dh)",
                    self.pid, self.interval // 3600)

        while True:
            cycle_start = time.time()
            self.cycle_count += 1
            self._seq_counter = 0

            if self._check_kill_switch():
                logger.info("B-mode kill switch active. Halting.")
                break

            cycle_stats = {
                "cycle": self.cycle_count,
                "ts": _now_iso(),
                "items_harvested": 0,
                "items_scored_yes": 0,
                "items_after_dedup": 0,
                "sources": {},
            }

            try:
                # Phase 1: HEALTH
                health = self._phase_health_check()
                if not health["ok"]:
                    logger.warning("B-mode: unhealthy — %s", health.get("reason"))
                    self._log_cycle(cycle_stats, status="unhealthy")
                    await asyncio.sleep(self.interval)
                    continue

                # Phase 2: HARVEST
                harvest = await self._phase_harvest()
                cycle_stats["items_harvested"] = len(harvest)
                cycle_stats["sources"] = {}
                for item in harvest:
                    src = item["source"]
                    cycle_stats["sources"][src] = cycle_stats["sources"].get(src, 0) + 1

                # Phase 3: SCORE
                scored = await self._phase_score(harvest)
                cycle_stats["items_scored_yes"] = len(scored)

                # Phase 4: DEDUP
                deduped = self._phase_dedup(scored)
                cycle_stats["items_after_dedup"] = len(deduped)

                # Phase 5: STORE
                self._phase_store(deduped)

                # Phase 6: MAINTAIN
                self._phase_maintain()

                self._log_cycle(cycle_stats, status="completed")

            except Exception as e:
                logger.error("B-mode cycle %d failed: %s", self.cycle_count, e, exc_info=True)
                self._log_cycle(cycle_stats, status="error", error=str(e))

            elapsed = time.time() - cycle_start
            sleep_time = max(0, self.interval - elapsed)
            logger.info("B-mode cycle %d complete (%.0fs). Harvested=%d, scored=%d, stored=%d. Next in %.0fs.",
                        self.cycle_count, elapsed,
                        cycle_stats["items_harvested"],
                        cycle_stats["items_scored_yes"],
                        cycle_stats["items_after_dedup"],
                        sleep_time)
            await asyncio.sleep(sleep_time)

    # === PHASE 1: HEALTH ===

    def _phase_health_check(self) -> dict:
        """Daemon health + disk space."""
        # Disk check
        try:
            stat = os.statvfs(str(self.project_path))
            free_gb = (stat.f_bavail * stat.f_frsize) / (1024**3)
            if free_gb < 1.0:
                return {"ok": False, "reason": f"disk_low_{free_gb:.1f}GB"}
        except Exception:
            pass

        return {"ok": True}

    # === PHASE 2: HARVEST ===

    async def _phase_harvest(self) -> list[dict]:
        """Poll all feed sources. HTTP only. Process hypothesis directives first."""
        items: list[dict] = []

        # Process hypothesis harvest directives BEFORE default sources
        directive_items = self._process_harvest_directives()
        items.extend(directive_items)

        harvesters = [
            ("arxiv", self._harvest_arxiv),
            ("pubmed", self._harvest_pubmed),
            ("clinicaltrials", self._harvest_clinicaltrials),
            ("europepmc", self._harvest_europepmc),
            ("biorxiv", self._harvest_biorxiv),
            ("medrxiv", self._harvest_medrxiv),
            ("github", self._harvest_github),
            ("local", self._harvest_local),
        ]

        for source_name, harvester in harvesters:
            breaker = self.breakers[source_name]
            if not breaker.allow():
                logger.debug("B-mode: %s circuit breaker open — skipping", source_name)
                continue

            try:
                source_items = harvester()
                items.extend(source_items)
                breaker.record_success()
                logger.info("B-mode: %s harvested %d items", source_name, len(source_items))
            except Exception as e:
                breaker.record_failure()
                logger.warning("B-mode: %s harvest failed: %s", source_name, e)

        return items

    def _process_harvest_directives(self) -> list[dict]:
        """Read and execute hypothesis harvest directives.

        Processes BOTH confirming and falsifying query sets.
        Archives consumed directives to prevent re-processing.
        """
        directive_dir = self.project_path / ".research" / "harvest_directives"
        archive_dir = directive_dir / "archive"

        if not directive_dir.exists():
            return []

        items: list[dict] = []

        for f in sorted(directive_dir.glob("uh-*.json")):
            try:
                directive = json.loads(f.read_text())
            except (json.JSONDecodeError, OSError) as e:
                logger.warning("B-mode: skipping malformed directive %s: %s", f.name, e)
                continue

            directive_id = directive.get("directive_id", f.stem)
            queries = directive.get("search_queries", {})

            # Process CONFIRMING queries
            for source, source_queries in queries.get("confirming", {}).items():
                harvester = self._get_harvester_for_source(source)
                if not harvester:
                    continue
                for query in source_queries:
                    try:
                        source_items = harvester(override_query=query,
                                                 max_items=directive.get("max_items_per_source", 10))
                        for item in source_items:
                            item["harvest_directive"] = directive_id
                            item["harvest_intent"] = "confirming"
                        items.extend(source_items)
                    except Exception as e:
                        logger.warning("B-mode: directive %s %s query failed: %s",
                                       directive_id, source, e)

            # Process FALSIFYING queries (P1-1: counter-evidence)
            for source, source_queries in queries.get("falsifying", {}).items():
                harvester = self._get_harvester_for_source(source)
                if not harvester:
                    continue
                for query in source_queries:
                    try:
                        source_items = harvester(override_query=query,
                                                 max_items=directive.get("max_items_per_source", 5))
                        for item in source_items:
                            item["harvest_directive"] = directive_id
                            item["harvest_intent"] = "falsifying"
                        items.extend(source_items)
                    except Exception as e:
                        logger.warning("B-mode: directive %s %s falsifying query failed: %s",
                                       directive_id, source, e)

            # Archive the consumed directive
            archive_dir.mkdir(parents=True, exist_ok=True)
            archive_path = archive_dir / f"{f.stem}-{_now_iso()[:10]}.json"
            try:
                directive["consumed_at"] = _now_iso()
                archive_path.write_text(json.dumps(directive, indent=2))
                f.unlink()
                logger.info("B-mode: consumed directive %s (%d items harvested)",
                            directive_id, len(items))
            except OSError as e:
                logger.warning("B-mode: could not archive directive %s: %s", f.name, e)

        return items

    def _get_harvester_for_source(self, source: str):
        """Map source name to harvester function. Returns None if unsupported."""
        mapping = {
            "pubmed": self._harvest_pubmed,
            "arxiv": self._harvest_arxiv,
            "clinicaltrials": self._harvest_clinicaltrials,
            "europepmc": self._harvest_europepmc,
            "biorxiv": self._harvest_biorxiv,
            "medrxiv": self._harvest_medrxiv,
        }
        return mapping.get(source)

    def _harvest_arxiv(self, override_query: str | None = None,
                       max_items: int | None = None) -> list[dict]:
        """Fetch from ArXiv API (Atom XML)."""
        query = override_query or (
            "all:orexin OR all:OX2R OR all:OX1R OR all:hypocretin OR all:HCRT OR "
            "(all:ADHD AND all:arousal) OR all:\"orexin agonist\" OR "
            "all:\"neuropeptide ADHD\" OR all:\"circadian ADHD\" OR "
            "all:\"orexin neuron\" OR all:\"lateral hypothalamus\" OR "
            "all:\"orexin signaling\" OR all:\"orexin circuit\" OR "
            "all:\"orexin dysregulation\" OR all:\"hypocretin neuron\""
        )
        results_limit = max_items or config.RESEARCH_B_MAX_ITEMS_PER_SOURCE
        url = (
            f"https://export.arxiv.org/api/query?"
            f"search_query={urllib.parse.quote(query)}"
            f"&sortBy=submittedDate&sortOrder=descending"
            f"&max_results={results_limit}"
        )

        # Retry with exponential backoff: ArXiv enforces 1 req/3s and 429s on bursts
        data: bytes = b""  # assigned on successful fetch; loop raises on all failures
        max_retries = 4
        for attempt in range(max_retries):
            try:
                req = urllib.request.Request(url)
                with urllib.request.urlopen(req, timeout=30, context=_SSL_CTX) as resp:
                    data = resp.read()
                break  # success — fall through to parse
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    wait = 20 * (2 ** attempt)  # 20s, 40s, 80s, 160s
                    logger.warning(
                        "B-mode: arxiv 429 rate-limit (attempt %d/%d), sleeping %ds",
                        attempt + 1, max_retries, wait,
                    )
                    time.sleep(wait)
                    if attempt == max_retries - 1:
                        raise
                else:
                    raise
            finally:
                # Always honour ArXiv's 3-req/10s policy between attempts
                time.sleep(5)

        if not data:
            return []

        root = ET.fromstring(data)
        ns = {"atom": "http://www.w3.org/2005/Atom"}

        items = []
        for entry in root.findall("atom:entry", ns):
            arxiv_id_raw = (entry.findtext("atom:id", "", ns) or "").strip()
            title_raw = (entry.findtext("atom:title", "", ns) or "").strip()
            summary = (entry.findtext("atom:summary", "", ns) or "").strip()
            published = (entry.findtext("atom:published", "", ns) or "")[:10]

            # Normalize multi-line titles
            title = re.sub(r"\s+", " ", title_raw)

            # Strip version suffix for dedup key (arxiv:2604.12345)
            arxiv_id = re.sub(r"v\d+$", "", arxiv_id_raw.split("/abs/")[-1])

            authors = []
            for author_el in entry.findall("atom:author", ns):
                name = (author_el.findtext("atom:name", "", ns) or "").strip()
                if name:
                    authors.append(name)

            if title:
                items.append(_make_inbox_item(
                    source="arxiv",
                    url=arxiv_id_raw,
                    title=title,
                    abstract=summary,
                    published=published,
                    authors=authors,
                    dedup_key=f"arxiv:{arxiv_id}",
                    seq=self._next_seq(),
                ))

        return items

    def _harvest_pubmed(self, override_query: str | None = None,
                        max_items: int | None = None) -> list[dict]:
        """Two-phase PubMed: esearch (JSON) -> efetch (XML)."""
        # Phase 1: esearch — get PMIDs
        search_term = override_query or (
            "(orexin OR hypocretin OR OX2R OR OX1R OR HCRT) AND "
            "(ADHD OR \"attention deficit\" OR arousal OR "
            "\"circadian rhythm\" OR \"sleep wake\" OR neuropeptide OR "
            "electrophysiology OR \"signal transduction\" OR \"lateral hypothalamus\" OR "
            "dysregulation OR \"molecular mechanism\" OR \"synaptic\" OR circuit)"
        )
        results_limit = max_items or config.RESEARCH_B_MAX_ITEMS_PER_SOURCE
        esearch_url = (
            f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?"
            f"db=pubmed&term={urllib.parse.quote(search_term)}"
            f"&reldate=14&datetype=edat"
            f"&retmax={results_limit}&retmode=json"
        )

        req = urllib.request.Request(esearch_url)
        with urllib.request.urlopen(req, timeout=30, context=_SSL_CTX) as resp:
            esearch_data = json.loads(resp.read())

        pmids = esearch_data.get("esearchresult", {}).get("idlist", [])
        if not pmids:
            return []

        # Filter against dedup index
        novel_pmids = [p for p in pmids if not self.dedup.is_duplicate(
            {"corpus_hash": "", "dedup_key": f"pmid:{p}"}
        )]
        if not novel_pmids:
            return []

        # Phase 2: efetch — get metadata for novel PMIDs
        pmid_str = ",".join(novel_pmids[:25])
        efetch_url = (
            f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?"
            f"db=pubmed&id={pmid_str}&retmode=xml"
        )

        req = urllib.request.Request(efetch_url)
        with urllib.request.urlopen(req, timeout=30, context=_SSL_CTX) as resp:
            efetch_data = resp.read()

        root = ET.fromstring(efetch_data)
        items = []

        # Month name -> number
        month_map = {
            "jan": "01", "feb": "02", "mar": "03", "apr": "04",
            "may": "05", "jun": "06", "jul": "07", "aug": "08",
            "sep": "09", "oct": "10", "nov": "11", "dec": "12",
        }

        for article in root.findall(".//PubmedArticle"):
            pmid = (article.findtext(".//PMID") or "").strip()
            title = (article.findtext(".//ArticleTitle") or "").strip()

            # Handle structured abstracts (multiple AbstractText elements)
            abstract_parts = []
            for atext in article.findall(".//AbstractText"):
                label = atext.get("Label", "")
                text = (atext.text or "").strip()
                if label and text:
                    abstract_parts.append(f"{label}: {text}")
                elif text:
                    abstract_parts.append(text)
            abstract = " ".join(abstract_parts)

            # Authors
            authors = []
            for author in article.findall(".//Author"):
                last = (author.findtext("LastName") or "").strip()
                init = (author.findtext("Initials") or "").strip()
                if last:
                    authors.append(f"{last} {init}".strip())

            # Publication date
            pub_date = ""
            date_el = article.find(".//ArticleDate")
            if date_el is not None:
                y = date_el.findtext("Year") or ""
                m = date_el.findtext("Month") or "01"
                d = date_el.findtext("Day") or "01"
                pub_date = f"{y}-{m.zfill(2)}-{d.zfill(2)}"
            else:
                # Fallback: JournalIssue/PubDate
                pd = article.find(".//JournalIssue/PubDate")
                if pd is not None:
                    y = pd.findtext("Year") or ""
                    m_raw = (pd.findtext("Month") or "01").lower()[:3]
                    m = month_map.get(m_raw, m_raw.zfill(2))
                    pub_date = f"{y}-{m}"

            if title and pmid:
                items.append(_make_inbox_item(
                    source="pubmed",
                    url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                    title=title,
                    abstract=abstract,
                    published=pub_date,
                    authors=authors,
                    dedup_key=f"pmid:{pmid}",
                    seq=self._next_seq(),
                ))

        return items

    def _harvest_clinicaltrials(self, override_query: str | None = None,
                                max_items: int | None = None) -> list[dict]:
        """ClinicalTrials.gov v2 API."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")

        query_term = urllib.parse.quote(
            override_query or (
                "orexin OR OX2R agonist OR hypocretin OR ALKS 7290"
                " OR oveporexton OR alixorexton"
            )
        )
        date_filter = urllib.parse.quote(
            f"AREA[LastUpdatePostDate]RANGE[{week_ago},{today}]"
        )
        url = (
            f"https://clinicaltrials.gov/api/v2/studies?"
            f"query.term={query_term}"
            f"&filter.advanced={date_filter}"
            f"&pageSize=20"
        )

        # ClinicalTrials.gov blocks Python urllib — use curl
        result = subprocess.run(
            ["curl", "-s", "--max-time", "30",
             "-H", "Accept: application/json", url],
            capture_output=True, text=True, timeout=35,
        )
        if result.returncode != 0 or not result.stdout.strip():
            raise RuntimeError(f"curl exit={result.returncode} stderr={result.stderr[:200]}")
        data = json.loads(result.stdout)

        items = []
        for study in data.get("studies", []):
            proto = study.get("protocolSection", {})
            ident = proto.get("identificationModule", {})
            status_mod = proto.get("statusModule", {})
            desc = proto.get("descriptionModule", {})

            nct_id = ident.get("nctId", "")
            title = ident.get("briefTitle", "") or ident.get("officialTitle", "")
            brief_summary = desc.get("briefSummary", "")
            overall_status = status_mod.get("overallStatus", "")
            last_update = status_mod.get("lastUpdatePostDateStruct", {}).get("date", "")

            if nct_id and title:
                items.append(_make_inbox_item(
                    source="clinicaltrials",
                    url=f"https://clinicaltrials.gov/study/{nct_id}",
                    title=f"[{overall_status}] {title}",
                    abstract=brief_summary,
                    published=last_update,
                    dedup_key=f"nct:{nct_id}",
                    seq=self._next_seq(),
                ))

        return items

    def _harvest_europepmc(self, override_query: str | None = None,
                           max_items: int | None = None) -> list[dict]:
        """Europe PMC — indexes bioRxiv/medRxiv with server-side filtering."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")

        if override_query:
            query = f"{override_query} AND SRC:PPR AND FIRST_PDATE:[{week_ago} TO {today}]"
        else:
            query = (
                "(orexin OR OX2R OR hypocretin) AND (ADHD OR arousal) "
                f"AND SRC:PPR AND FIRST_PDATE:[{week_ago} TO {today}]"
            )
        url = (
            f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?"
            f"query={urllib.parse.quote(query)}"
            f"&format=json&pageSize={config.RESEARCH_B_MAX_ITEMS_PER_SOURCE}"
        )

        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=30, context=_SSL_CTX) as resp:
            data = json.loads(resp.read())

        items = []
        for result in data.get("resultList", {}).get("result", []):
            ext_id = result.get("id", "")
            source_db = result.get("source", "PPR")
            title = result.get("title", "")
            abstract = result.get("abstractText", "")
            pub_date = result.get("firstPublicationDate", "")
            doi = result.get("doi", "")

            authors = []
            for a in result.get("authorList", {}).get("author", []):
                name = a.get("fullName", "")
                if name:
                    authors.append(name)

            paper_url = f"https://doi.org/{doi}" if doi else f"https://europepmc.org/article/{source_db}/{ext_id}"

            if title:
                items.append(_make_inbox_item(
                    source="europepmc",
                    url=paper_url,
                    title=title,
                    abstract=abstract,
                    published=pub_date,
                    authors=authors,
                    dedup_key=f"europepmc:{ext_id}",
                    seq=self._next_seq(),
                ))

        return items

    def _harvest_biorxiv(self, override_query: str | None = None,
                         max_items: int | None = None) -> list[dict]:
        """bioRxiv preprint API — pull-and-filter by keyword."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")

        base_keywords = {"orexin", "hypocretin", "ox1r", "ox2r", "hcrt", "adhd",
                          "attention deficit", "narcolepsy", "suvorexant", "lemborexant",
                          "tak-861", "oveporexton", "alks 7290", "alixorexton", "daridorexant",
                          "prepro-orexin", "lateral hypothalamus", "perifornical",
                          "locus coeruleus", "orexin neuron", "orexin circuit",
                          "orexin dysregulation", "orexin signaling", "dynorphin",
                          "hcrtr1", "hcrtr2", "orexin receptor", "hypocretin neuron",
                          "orexin electrophysiology", "orexin autoimmune"}
        # If override_query provided, add its terms to keyword filter
        if override_query:
            keywords = base_keywords | set(override_query.lower().split())
        else:
            keywords = base_keywords

        items = []
        # Fetch neuroscience + pharmacology categories to keep volume low
        for category in ["neuroscience", "pharmacology_and_toxicology"]:
            cursor = 0
            while True:
                url = (f"https://api.biorxiv.org/details/biorxiv/"
                       f"{week_ago}/{today}/{cursor}/json?category={category}")
                result = subprocess.run(
                    ["curl", "-s", "--max-time", "30", url],
                    capture_output=True, text=True, timeout=35,
                )
                if result.returncode != 0 or not result.stdout.strip():
                    break
                try:
                    data = json.loads(result.stdout)
                except json.JSONDecodeError:
                    break

                msg = data.get("messages", [{}])[0]
                if msg.get("status") != "ok":
                    break

                collection = data.get("collection", [])
                if not collection:
                    break

                for paper in collection:
                    text = f"{paper.get('title', '')} {paper.get('abstract', '')}".lower()
                    if any(kw in text for kw in keywords):
                        doi = paper.get("doi", "")
                        items.append(_make_inbox_item(
                            source="biorxiv",
                            url=f"https://www.biorxiv.org/content/{doi}",
                            title=paper.get("title", ""),
                            abstract=paper.get("abstract", ""),
                            published=paper.get("date", ""),
                            dedup_key=f"biorxiv:{doi}",
                            seq=self._next_seq(),
                            authors=[a.strip() for a in paper.get("authors", "").split(";") if a.strip()],
                        ))

                total = int(msg.get("total", 0))
                cursor += len(collection)
                if cursor >= total:
                    break
                time.sleep(1)  # Rate limit: 1 req/sec

        return items

    def _harvest_medrxiv(self, override_query: str | None = None,
                         max_items: int | None = None) -> list[dict]:
        """medRxiv preprint API — pull all and filter client-side (category filter not supported)."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")

        base_keywords = {"orexin", "hypocretin", "ox1r", "ox2r", "hcrt", "adhd",
                          "attention deficit", "narcolepsy", "suvorexant", "lemborexant",
                          "tak-861", "oveporexton", "alks 7290", "alixorexton", "daridorexant",
                          "prepro-orexin", "lateral hypothalamus", "perifornical",
                          "locus coeruleus", "orexin neuron", "orexin circuit",
                          "orexin dysregulation", "orexin signaling", "dynorphin",
                          "hcrtr1", "hcrtr2", "orexin receptor", "hypocretin neuron",
                          "orexin electrophysiology", "orexin autoimmune"}
        if override_query:
            keywords = base_keywords | set(override_query.lower().split())
        else:
            keywords = base_keywords

        items = []
        cursor = 0
        while True:
            url = (f"https://api.medrxiv.org/details/medrxiv/"
                   f"{week_ago}/{today}/{cursor}/json")
            result = subprocess.run(
                ["curl", "-s", "--max-time", "30", url],
                capture_output=True, text=True, timeout=35,
            )
            if result.returncode != 0 or not result.stdout.strip():
                break
            try:
                data = json.loads(result.stdout)
            except json.JSONDecodeError:
                break

            msg = data.get("messages", [{}])[0]
            if msg.get("status") != "ok":
                break

            collection = data.get("collection", [])
            if not collection:
                break

            for paper in collection:
                text = f"{paper.get('title', '')} {paper.get('abstract', '')}".lower()
                if any(kw in text for kw in keywords):
                    doi = paper.get("doi", "")
                    items.append(_make_inbox_item(
                        source="medrxiv",
                        url=f"https://www.medrxiv.org/content/{doi}",
                        title=paper.get("title", ""),
                        abstract=paper.get("abstract", ""),
                        published=paper.get("date", ""),
                        dedup_key=f"medrxiv:{doi}",
                        seq=self._next_seq(),
                        authors=[a.strip() for a in paper.get("authors", "").split(";") if a.strip()],
                    ))

            total = int(msg.get("total", 0))
            cursor += len(collection)
            if cursor >= total:
                break
            time.sleep(1)  # Rate limit: 1 req/sec

        return items

    def _harvest_github(self) -> list[dict]:
        """GitHub repository and code search via gh CLI."""
        week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")

        try:
            result = subprocess.run(
                ["gh", "api", "search/repositories",
                 "-f", f"q=orexin OR OX2R OR hypocretin pushed:>{week_ago}",
                 "-f", "sort=updated", "-f", "per_page=20"],
                capture_output=True, text=True, timeout=30,
            )
            if result.returncode != 0:
                return []

            data = json.loads(result.stdout)
        except (subprocess.TimeoutExpired, FileNotFoundError, json.JSONDecodeError):
            return []

        items = []
        for repo in data.get("items", []):
            name = repo.get("full_name", "")
            desc = repo.get("description", "") or ""
            url = repo.get("html_url", "")
            updated = (repo.get("updated_at", "") or "")[:10]

            if name:
                items.append(_make_inbox_item(
                    source="github",
                    url=url,
                    title=f"[GitHub] {name}",
                    abstract=desc,
                    published=updated,
                    dedup_key=f"github:{name}",
                    seq=self._next_seq(),
                ))

        return items

    def _harvest_local(self) -> list[dict]:
        """Scan local directories for recently modified files."""
        scan_dirs = [
            Path.home() / "Downloads",
            Path.home() / "Documents",
            Path.home() / "Desktop",
        ]
        scan_extensions = {".pdf", ".md", ".txt", ".docx"}
        cutoff = time.time() - (24 * 3600)  # Last 24 hours

        items = []
        for scan_dir in scan_dirs:
            if not scan_dir.exists():
                continue
            try:
                for f in scan_dir.iterdir():
                    if (f.is_file() and
                        f.suffix.lower() in scan_extensions and
                        f.stat().st_mtime > cutoff):

                        # Relevance check: filename must contain a relevant term
                        name_lower = f.name.lower()
                        relevant_terms = {"orexin", "adhd", "ox2r", "hypocretin",
                                         "neuropeptide", "circadian", "arousal"}
                        if not any(t in name_lower for t in relevant_terms):
                            continue

                        items.append(_make_inbox_item(
                            source="local_file",
                            url=f"file://{f}",
                            title=f.name,
                            abstract=f"[Local file: {f.suffix} in {scan_dir.name}, "
                                     f"modified {datetime.fromtimestamp(f.stat().st_mtime).strftime('%Y-%m-%d %H:%M')}]",
                            published=datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d"),
                            dedup_key=f"local:{f.name}:{int(f.stat().st_mtime)}",
                            seq=self._next_seq(),
                        ))
            except PermissionError:
                continue

        return items

    # === PHASE 3: SCORE ===

    async def _phase_score(self, items: list[dict]) -> list[dict]:
        """Score items for relevance using one Haiku CLI call."""
        if not items:
            return []

        prompt = self._build_batch_scoring_prompt(items)

        try:
            result = subprocess.run(
                [*config.CLAUDE_RESEARCH_B_FLAGS, prompt],
                capture_output=True, text=True,
                timeout=120,
            )
            scores = self._parse_batch_scores(result.stdout, items)
            scored = []
            for item, is_relevant in zip(items, scores):
                if is_relevant:
                    item["relevance_score"] = 1
                    scored.append(item)
                else:
                    item["relevance_score"] = 0
            return scored
        except subprocess.TimeoutExpired:
            logger.warning("B-mode: scoring timed out — passing all items through")
            return items
        except Exception as e:
            logger.error("B-mode: scoring failed: %s — passing all items through", e)
            return items  # Fail-open

    def _build_batch_scoring_prompt(self, items: list[dict]) -> str:
        """Build batch scoring prompt for Haiku."""
        item_lines = []
        for i, item in enumerate(items):
            abstract_preview = (item.get("abstract") or "")[:200]
            item_lines.append(f"[{i}] {item['title']}\n{abstract_preview}")

        return (
            "Rate each item's relevance to: orexin/ADHD research, OX2R agonist "
            "pharmacology, neuropeptide therapy, circadian arousal disorders, "
            "computational drug design targeting the orexin system, "
            "orexin molecular biology (synthesis/processing/release), "
            "orexin neuron electrophysiology, OX1R/OX2R signal transduction, "
            "orexin circuit topology, or orexin dysregulation mechanisms.\n\n"
            + "\n\n".join(item_lines)
            + "\n\nFor each item, respond with ONLY its number and YES or NO, "
            "one per line:\n[0] YES\n[1] NO\n...etc"
        )

    def _parse_batch_scores(self, output: str, items: list[dict]) -> list[bool]:
        """Parse Haiku's [N] YES/NO batch response."""
        scores = [True] * len(items)  # Default: fail-open (True)

        # Match patterns like [0] YES, [1] NO, [2] yes, etc.
        parsed_count = 0
        for match in re.finditer(r'\[(\d+)\]\s*(YES|NO|yes|no)', output):
            idx = int(match.group(1))
            is_yes = match.group(2).upper() == "YES"
            if 0 <= idx < len(items):
                scores[idx] = is_yes
                if is_yes:
                    items[idx]["relevance_reason"] = "Haiku: relevant"
                else:
                    items[idx]["relevance_reason"] = "Haiku: not relevant"
                parsed_count += 1

        if parsed_count < len(items):
            logger.warning("B-mode: parsed %d/%d scores (unparsed default to YES)",
                          parsed_count, len(items))

        return scores

    # === PHASE 4: DEDUP ===

    def _phase_dedup(self, items: list[dict]) -> list[dict]:
        """Cross-cycle deduplication."""
        novel = []
        for item in items:
            if not self.dedup.is_duplicate(item):
                self.dedup.register(item)
                novel.append(item)
        self.dedup.save()
        return novel

    # === PHASE 5: STORE ===

    def _phase_store(self, items: list[dict]):
        """Atomic JSONL write via temp+rename."""
        if not items:
            return

        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")
        target = self.inbox_dir / f"{timestamp}.jsonl"
        tmp = self.inbox_dir / f".tmp-{uuid4().hex[:8]}.jsonl"

        with open(tmp, "w") as f:
            for item in items:
                f.write(json.dumps(item) + "\n")

        # Atomic rename (safe on same filesystem)
        os.rename(str(tmp), str(target))
        logger.info("B-mode: stored %d items to %s", len(items), target.name)

    # === PHASE 6: MAINTAIN ===

    def _phase_maintain(self):
        """Prune dedup index, clean old inbox files, rotate logs."""
        # Prune dedup
        self.dedup.prune(config.RESEARCH_B_DEDUP_RETENTION_DAYS)
        self.dedup.save()

        # Clean inbox files older than 7 days (B owns these files)
        cutoff = time.time() - (7 * 86400)
        for f in self.inbox_dir.glob("*.jsonl"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
                    logger.debug("B-mode: cleaned old inbox file %s", f.name)
            except OSError:
                pass

        # Rotate cycle log
        self._rotate_jsonl(self.cycle_log_path)

    # === UTILITIES ===

    def _check_kill_switch(self) -> bool:
        """B has its own kill switch plus the global one."""
        return ((config.STATE_DIR / "RESEARCH_STOP").exists() or
                (config.STATE_DIR / "RESEARCH_B_STOP").exists())

    def _next_seq(self) -> int:
        """Monotonically increasing sequence number per cycle."""
        self._seq_counter += 1
        return self._seq_counter

    def _log_cycle(self, stats: dict, status: str = "completed", error: str = ""):
        """Append cycle stats to JSONL log."""
        entry = {**stats, "status": status}
        if error:
            entry["error"] = error
        try:
            with open(self.cycle_log_path, "a") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError:
            pass

    def _rotate_jsonl(self, path: Path):
        """Rotate JSONL log if > JSONL_MAX_SIZE_MB."""
        if path.exists() and path.stat().st_size > JSONL_MAX_SIZE_MB * 1024 * 1024:
            archive = path.with_suffix(
                f".{datetime.now().strftime('%Y%m%d')}.jsonl.gz"
            )
            try:
                with open(path, "rb") as f_in, gzip.open(archive, "wb") as f_out:
                    shutil.copyfileobj(f_in, f_out)
                path.write_text("")
                logger.info("B-mode: rotated %s -> %s", path.name, archive.name)
            except OSError as e:
                logger.warning("B-mode: log rotation failed: %s", e)

    def _read_daemon_token(self) -> str:
        token_path = config.STATE_DIR / "daemon-token"
        return token_path.read_text().strip() if token_path.exists() else ""

    def _api_post(self, path: str, data: dict | None = None):
        """POST to daemon API."""
        try:
            body = json.dumps(data or {}).encode()
            req = urllib.request.Request(
                f"http://127.0.0.1:{self._port}{path}",
                data=body,
                headers={
                    "Authorization": f"Bearer {self._token}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            urllib.request.urlopen(req, timeout=5)
        except Exception:
            pass


# === CLI Entry Point ===


def main():
    parser = argparse.ArgumentParser(description="Research Scout (B-mode)")
    parser.add_argument("--project", required=True, help="Project path")
    parser.add_argument("--interval", type=int, default=None,
                        help="Override interval in hours")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )

    if args.interval:
        config.RESEARCH_B_INTERVAL_HOURS = args.interval

    scout = ResearchScout(args.project)
    asyncio.run(scout.run_forever())


if __name__ == "__main__":
    main()
