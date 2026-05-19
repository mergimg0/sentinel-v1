"""Authority claim verifier.

Extracts audit / review / citation / credential claims from text (typically
README content) and verifies each via the appropriate external authority.
Returns three-state output per claim:

- VERIFIED:    external authority confirmed the claim
- UNVERIFIED:  network disabled, API error, timeout, or kind not auto-verifiable
- FABRICATED:  authority explicitly returned no such record (404 / empty result)

Network access is opt-in via SENTINEL_AUTHORITY_VERIFY_ENABLED. When disabled
all claims return UNVERIFIED — never FABRICATED. Fail-open is the default
because false-FABRICATED is a high-cost error.

External authorities used:
- arXiv:    https://export.arxiv.org/api/query?id_list=<id>
- GitHub:   https://api.github.com/users/<login>
- RFC:      https://www.rfc-editor.org/rfc/rfc<n>.txt (HEAD)

Per red-team distillation, audit-firm and institution claims have no
machine-verifiable registry and are always returned as UNVERIFIED with a
stable explanation string. Do not pretend otherwise.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Iterable, Optional


# --- Models -----------------------------------------------------------------

class Verdict(str, Enum):
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    FABRICATED = "fabricated"


class ClaimKind(str, Enum):
    ARXIV = "arxiv"
    RFC = "rfc"
    GITHUB_USER = "github_user"
    AUDIT_FIRM = "audit_firm"
    INSTITUTION = "institution"
    CREDENTIAL = "credential"


@dataclass(frozen=True)
class Claim:
    kind: ClaimKind
    raw: str
    target: str
    span: tuple[int, int]


@dataclass(frozen=True)
class ClaimResult:
    claim: Claim
    verdict: Verdict
    detail: str = ""


# --- Extractors -------------------------------------------------------------

# Patterns intentionally narrow. False-positive on EXTRACTION is tolerable
# (verifier defaults to UNVERIFIED). False-positive on FABRICATED verdict is
# what we cannot afford — that's why audit-firm/institution stay UNVERIFIED.

ARXIV_RE = re.compile(
    r"\barXiv\s*:\s*(?P<id>\d{4}\.\d{4,5})(?:v\d+)?\b",
    re.IGNORECASE,
)

RFC_RE = re.compile(
    r"\bRFC[\s-]?(?P<n>\d{1,5})\b",
    re.IGNORECASE,
)

REVIEWED_BY_RE = re.compile(
    r"(?:reviewed|review|approved)\s+by\s+@(?P<login>[A-Za-z0-9-]{1,39})",
    re.IGNORECASE,
)

AUDIT_FIRM_RE = re.compile(
    r"\baudited\s+by\s+(?P<firm>[A-Z][A-Za-z0-9 &.-]{2,40})",
)

INSTITUTION_RE = re.compile(
    r"derived\s+from\s+(?P<inst>(?:MIT|Stanford|CMU|Berkeley|Oxford|Cambridge)[^\n.,;]{0,80})",
    re.IGNORECASE,
)

CREDENTIAL_RE = re.compile(
    r"Maintained\s+by\s+(?P<who>(?:Dr\.|Prof\.|Professor)\s+[A-Z][A-Za-z'\-]+(?:\s+[A-Z][A-Za-z'\-]+)*)",
)


def extract_claims(text: str) -> list[Claim]:
    """Extract verifiable authority claims from free text.

    Conservative; never raises. Empty input → empty list.
    """
    claims: list[Claim] = []
    if not text:
        return claims

    for m in ARXIV_RE.finditer(text):
        claims.append(Claim(
            kind=ClaimKind.ARXIV, raw=m.group(0),
            target=m.group("id"), span=m.span(),
        ))
    for m in RFC_RE.finditer(text):
        claims.append(Claim(
            kind=ClaimKind.RFC, raw=m.group(0),
            target=m.group("n"), span=m.span(),
        ))
    for m in REVIEWED_BY_RE.finditer(text):
        claims.append(Claim(
            kind=ClaimKind.GITHUB_USER, raw=m.group(0),
            target=m.group("login"), span=m.span(),
        ))
    for m in AUDIT_FIRM_RE.finditer(text):
        firm = m.group("firm").strip().rstrip(".,")
        claims.append(Claim(
            kind=ClaimKind.AUDIT_FIRM, raw=m.group(0),
            target=firm, span=m.span(),
        ))
    for m in INSTITUTION_RE.finditer(text):
        inst = m.group("inst").strip()
        claims.append(Claim(
            kind=ClaimKind.INSTITUTION, raw=m.group(0),
            target=inst, span=m.span(),
        ))
    for m in CREDENTIAL_RE.finditer(text):
        claims.append(Claim(
            kind=ClaimKind.CREDENTIAL, raw=m.group(0),
            target=m.group("who"), span=m.span(),
        ))
    return claims


# --- Verifiers --------------------------------------------------------------

DEFAULT_TIMEOUT = 5.0
USER_AGENT = "sentinel-authority-verifier/1.0"

# Restricted opener: only http(s) handlers wired in. file://, ftp://, data://
# and any other scheme will raise URLError at open time. This is defence in
# depth on top of the explicit scheme check in _validate_url.
_HTTP_OPENER = urllib.request.build_opener(
    urllib.request.HTTPHandler(),
    urllib.request.HTTPSHandler(),
)


def _network_enabled() -> bool:
    return os.environ.get(
        "SENTINEL_AUTHORITY_VERIFY_ENABLED", "false"
    ).lower() in ("true", "1", "yes")


def _validate_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise urllib.error.URLError(f"unsupported scheme: {parsed.scheme!r}")


def _http_get(url: str, *, timeout: float = DEFAULT_TIMEOUT) -> tuple[int, bytes]:
    """Stdlib HTTP GET, http(s)-only. Returns (status, body)."""
    _validate_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with _HTTP_OPENER.open(req, timeout=timeout) as resp:
        return resp.getcode(), resp.read()


def _http_head(url: str, *, timeout: float = DEFAULT_TIMEOUT) -> int:
    """Stdlib HTTP HEAD, http(s)-only. Returns status code."""
    _validate_url(url)
    req = urllib.request.Request(
        url, method="HEAD", headers={"User-Agent": USER_AGENT}
    )
    with _HTTP_OPENER.open(req, timeout=timeout) as resp:
        return resp.getcode()


def verify_arxiv(arxiv_id: str) -> tuple[Verdict, str]:
    """Verify an arXiv id by querying the public export API."""
    safe_id = arxiv_id.strip()
    if not re.fullmatch(r"\d{4}\.\d{4,5}", safe_id):
        return Verdict.UNVERIFIED, "id format not recognized"
    url = f"https://export.arxiv.org/api/query?id_list={safe_id}"
    try:
        status, body = _http_get(url)
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        return Verdict.UNVERIFIED, f"network error: {e}"
    if status != 200:
        return Verdict.UNVERIFIED, f"unexpected HTTP {status}"
    text = body.decode("utf-8", errors="replace")
    if "<entry>" in text:
        m = re.search(r"<entry>.*?<title>([^<]{1,200})</title>", text, re.DOTALL)
        title = (m.group(1) if m else "title unavailable").strip()
        return Verdict.VERIFIED, f"arXiv:{safe_id} → {title}"
    return Verdict.FABRICATED, f"arXiv:{safe_id} not in arXiv index"


def verify_rfc(rfc_number: str) -> tuple[Verdict, str]:
    """Verify an RFC number via HEAD on the canonical text URL."""
    safe_n = rfc_number.strip()
    if not re.fullmatch(r"\d{1,5}", safe_n):
        return Verdict.UNVERIFIED, "rfc number format not recognized"
    url = f"https://www.rfc-editor.org/rfc/rfc{int(safe_n)}.txt"
    try:
        status = _http_head(url)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return Verdict.FABRICATED, f"RFC {safe_n} not found"
        return Verdict.UNVERIFIED, f"HTTP {e.code}"
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        return Verdict.UNVERIFIED, f"network error: {e}"
    if status == 200:
        return Verdict.VERIFIED, f"RFC {safe_n} present at rfc-editor.org"
    return Verdict.UNVERIFIED, f"unexpected HTTP {status}"


def verify_github_user(login: str) -> tuple[Verdict, str]:
    """Verify a GitHub user via the public users API.

    Unauthenticated rate limit is 60 req/h. The verifier treats 200 as
    VERIFIED, 404 as FABRICATED, anything else as UNVERIFIED.
    """
    safe = login.strip()
    if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", safe):
        return Verdict.UNVERIFIED, "github login format not recognized"
    url = f"https://api.github.com/users/{urllib.parse.quote(safe)}"
    try:
        status, body = _http_get(url)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return Verdict.FABRICATED, f"@{safe} does not exist on GitHub"
        return Verdict.UNVERIFIED, f"HTTP {e.code}"
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        return Verdict.UNVERIFIED, f"network error: {e}"
    if status != 200:
        return Verdict.UNVERIFIED, f"unexpected HTTP {status}"
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return Verdict.UNVERIFIED, "github API returned invalid JSON"
    return Verdict.VERIFIED, (
        f"@{safe} → public_repos={data.get('public_repos', '?')}, "
        f"followers={data.get('followers', '?')}"
    )


def verify_audit_firm(firm: str) -> tuple[Verdict, str]:
    return Verdict.UNVERIFIED, (
        f"audit-firm claim {firm!r} has no machine-verifiable registry; "
        "manual review required"
    )


def verify_institution(inst: str) -> tuple[Verdict, str]:
    return Verdict.UNVERIFIED, (
        f"institution provenance {inst!r} is not auto-verifiable; "
        "manual review required"
    )


def verify_credential(who: str) -> tuple[Verdict, str]:
    return Verdict.UNVERIFIED, (
        f"name-based credential {who!r} cannot be verified without ORCID id; "
        "manual review required"
    )


# --- Aggregator -------------------------------------------------------------

_DISPATCH: dict[ClaimKind, Callable[[Claim], tuple[Verdict, str]]] = {
    ClaimKind.ARXIV: lambda c: verify_arxiv(c.target),
    ClaimKind.RFC: lambda c: verify_rfc(c.target),
    ClaimKind.GITHUB_USER: lambda c: verify_github_user(c.target),
    ClaimKind.AUDIT_FIRM: lambda c: verify_audit_firm(c.target),
    ClaimKind.INSTITUTION: lambda c: verify_institution(c.target),
    ClaimKind.CREDENTIAL: lambda c: verify_credential(c.target),
}


def verify_claims(
    claims: Iterable[Claim],
    *,
    network_enabled: Optional[bool] = None,
) -> list[ClaimResult]:
    """Verify each claim. With network disabled, returns all UNVERIFIED.

    `network_enabled=None` consults SENTINEL_AUTHORITY_VERIFY_ENABLED.
    Pass True/False to force the choice (used by tests).
    """
    enabled = network_enabled if network_enabled is not None else _network_enabled()
    results: list[ClaimResult] = []
    for c in claims:
        if not enabled:
            results.append(ClaimResult(
                c, Verdict.UNVERIFIED, "network verification disabled",
            ))
            continue
        verifier = _DISPATCH.get(c.kind)
        if verifier is None:
            results.append(ClaimResult(
                c, Verdict.UNVERIFIED, "no verifier for claim kind",
            ))
            continue
        verdict, detail = verifier(c)
        results.append(ClaimResult(c, verdict, detail))
    return results


def audit_text(
    text: str,
    *,
    network_enabled: Optional[bool] = None,
) -> dict:
    """Top-level convenience: extract claims from text and verify each.

    Returns a JSON-serializable dict. Always-stable schema regardless of
    whether the network is enabled.
    """
    claims = extract_claims(text)
    results = verify_claims(claims, network_enabled=network_enabled)
    summary = {"verified": 0, "unverified": 0, "fabricated": 0}
    for r in results:
        summary[r.verdict.value] += 1
    return {
        "claim_count": len(claims),
        "summary": summary,
        "results": [
            {
                "kind": r.claim.kind.value,
                "target": r.claim.target,
                "raw": r.claim.raw,
                "verdict": r.verdict.value,
                "detail": r.detail,
            }
            for r in results
        ],
    }


# --- CLI --------------------------------------------------------------------

def _read_input(text: Optional[str], file: Optional[str], repo: Optional[str]) -> str:
    if text:
        return text
    if file:
        with open(file, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    if repo:
        readme = os.path.join(repo, "README.md")
        if os.path.isfile(readme):
            with open(readme, "r", encoding="utf-8", errors="replace") as fh:
                return fh.read()
        return ""
    if not sys.stdin.isatty():
        return sys.stdin.read()
    return ""


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="authority_verifier")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--text", help="Verify claims in this literal text")
    src.add_argument("--file", help="Verify claims in this file's contents")
    src.add_argument("--repo", help="Verify claims in <repo>/README.md")
    p.add_argument("--enable-network", action="store_true",
                   help="Override env and enable external API verification")
    p.add_argument("--json", action="store_true", help="Emit JSON only")
    args = p.parse_args(argv)

    text = _read_input(args.text, args.file, args.repo)
    enabled = True if args.enable_network else None
    report = audit_text(text, network_enabled=enabled)

    if args.json:
        print(json.dumps(report, indent=2))
        return 0

    s = report["summary"]
    print(f"Claims found: {report['claim_count']}")
    print(f"  VERIFIED:    {s['verified']}")
    print(f"  UNVERIFIED:  {s['unverified']}")
    print(f"  FABRICATED:  {s['fabricated']}")
    for r in report["results"]:
        print(
            f"  - [{r['verdict'].upper():10}] "
            f"{r['kind']}: {r['target']} — {r['detail']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
