"""Sibling-reference genomics context extractor for C-mode synthesis workers.

Reads the SIBLING-reference SNP report (~383KB, 609K SNPs from the user's own
genotyping array — NOT the research subject's own genome) and extracts
pharmacogenomics-relevant sections into a compact context block (~800-1200
tokens) cached separately so it does not collide with the hand-curated
.research/genomics_context.md.

Important framing: full siblings share ~50% of segregating autosomal variants.
Every variant surfaced from this extract is therefore a ~50% PRIOR for the
research subject (subj_001), NOT a confirmed genotype. The C-worker prompt
must label downstream conclusions accordingly.

Re-extracts only when source report hash changes.
"""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path

logger = logging.getLogger("sentinel.genomics")

# Sections to extract (case-insensitive match against H2 headers)
SECTIONS_TO_EXTRACT = [
    "Pharmacogenomics Report",
    "Neurotransmitter Architecture",
    "Sleep & Circadian Architecture",
    "Transporter and Receptor Status",
]

# Max chars per extracted section (keeps total block under ~1200 tokens)
MAX_SECTION_CHARS = 3000


class GenomicsContextExtractor:
    """Extract sibling-reference pharmacogenomics context for worker prompts.

    Output is explicitly labelled as sibling-reference (~50% prior) so the
    C-worker doesn't treat it as the research subject's own genotype.
    """

    def __init__(self, project_path: str, source_path: Path | None = None):
        self.project_path = Path(project_path)

        # Source path resolution order (env-driven; the consuming project's
        # config module is not importable from this daemon-level module):
        #   1. Explicit `source_path` arg (test injection)
        #   2. $CROHNS_DOSSIER_PATH/genome/sibling_reference_genome.md
        #   3. ~/private/crohns-research/genome/sibling_reference_genome.md (default)
        #   4. Legacy in-project path (back-compat — emits warning)
        import os
        if source_path is not None:
            self.source_path = source_path
        else:
            dossier_root = Path(
                os.environ.get(
                    "CROHNS_DOSSIER_PATH",
                    str(Path.home() / "private" / "crohns-research"),
                )
            )
            sibling = dossier_root / "genome" / "sibling_reference_genome.md"
            if sibling.exists():
                self.source_path = sibling
            else:
                # Last-resort fallback: legacy in-project path (will warn on miss)
                self.source_path = self.project_path / "Complete_Genetic_Architecture_Report.md"

        # Cache filename intentionally distinct from the hand-curated
        # .research/genomics_context.md so the two don't overwrite each other.
        self.cache_path = self.project_path / ".research" / "sibling_pgx_extract.md"
        self.hash_path = self.project_path / ".research" / "sibling_pgx_extract.hash"

    def extract(self) -> str:
        """Return cached context or re-extract if source changed."""
        if not self.source_path.exists():
            logger.warning(
                "Sibling-reference genome not found at %s "
                "(set CROHNS_DOSSIER_PATH or place the file at "
                "~/private/crohns-research/genome/sibling_reference_genome.md)",
                self.source_path,
            )
            return "[Sibling-reference genomics context unavailable — report not found]"

        current_hash = self._hash_source()

        if self.cache_path.exists() and self.hash_path.exists():
            cached_hash = self.hash_path.read_text().strip()
            if cached_hash == current_hash:
                logger.debug("Sibling-reference genomics cache hit (hash match)")
                return self.cache_path.read_text()

        logger.info("Extracting sibling-reference genomics context (source hash changed or no cache)")
        context = self._extract_sections()

        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(context)
        self.hash_path.write_text(current_hash)

        return context

    def _hash_source(self) -> str:
        """SHA256 of source report."""
        return hashlib.sha256(self.source_path.read_bytes()).hexdigest()

    def _extract_sections(self) -> str:
        """Parse markdown headers and extract matching sections."""
        content = self.source_path.read_text()
        lines = content.split("\n")

        # Build section index: list of (level, title_clean, start_line)
        sections: list[tuple[int, str, int]] = []
        for i, line in enumerate(lines):
            # Match H2 (##) and H3 (###) headers, strip numbering like "## 1." or "## 1.3"
            m = re.match(r'^(#{2,3})\s+(?:\d+[\.\d]*\s*)?(.+)$', line)
            if m:
                level = len(m.group(1))
                title = m.group(2).strip().rstrip("#").strip()
                sections.append((level, title, i))

        # Find sections matching our extraction targets
        extracted_parts: list[str] = []

        for target in SECTIONS_TO_EXTRACT:
            target_lower = target.lower()
            for idx, (level, title, start_line) in enumerate(sections):
                if target_lower in title.lower():
                    # Find end: next section at same or higher level
                    end_line = len(lines)
                    for next_level, _, next_start in sections[idx + 1:]:
                        if next_level <= level:
                            end_line = next_start
                            break

                    # Extract content
                    section_content = "\n".join(lines[start_line:end_line]).strip()

                    # Truncate if too long
                    if len(section_content) > MAX_SECTION_CHARS:
                        section_content = section_content[:MAX_SECTION_CHARS] + "\n[... truncated]"

                    extracted_parts.append(section_content)
                    break  # Take first match per target

        if not extracted_parts:
            logger.warning("No matching sections found in sibling-reference genome report")
            return "[Sibling-reference genomics context: no matching sections found]"

        # Assemble output with worker instructions
        body = "\n\n---\n\n".join(extracted_parts)

        return f"""## Sibling-Reference Pharmacogenomics Context

> **CRITICAL FRAMING:** All variants below are derived from the **sibling
> proband's** SNP report (the user's own genotyping array), NOT the research
> subject (subj_001) directly. Full siblings share ~50% of segregating
> autosomal variants on average; therefore every variant here represents a
> **~50% Bayesian prior** for the subject, not a confirmed genotype.
>
> When citing these in synthesis output, label findings explicitly as
> **[SIBLING-REFERENCE — 50% prior for subj_001]** and state that direct
> genotyping of the subject is required for confirmation.

{body}

---

### Worker Synthesis Instructions
When analyzing new research findings:
1. Treat any variant above as a 50% prior for subj_001, never as a confirmed genotype
2. Flag any drug/compound mentioned and assess CYP metabolism implications, but
   note "sibling-reference; subject not directly genotyped" on every PGx claim
3. Note BBB penetration relevance for any new small molecules (ABCB1/P-gp);
   sibling carriership of ABCB1 variants gives ~50% prior for subj_001
4. Cross-reference circadian findings against the specific clock gene variants
   above, applying the 50%-prior caveat
5. Mark genomics_relevance as "high" only if findings interact with a variant
   that is BOTH present in this sibling-reference AND for which 50% prior is
   clinically actionable
6. When a variant materially affects a recommendation, escalate the suggestion
   to "directly genotype subj_001 for [variant] before acting"
"""
