"""Tests for authority_verifier — claim extraction, verification, fail-open."""

import email.message
import json
import os
import sys
import urllib.error
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from authority_verifier import (  # noqa: E402
    ClaimKind,
    Verdict,
    audit_text,
    extract_claims,
    verify_arxiv,
    verify_audit_firm,
    verify_claims,
    verify_credential,
    verify_github_user,
    verify_institution,
    verify_rfc,
)


def _http_error(url: str, code: int, msg: str = "") -> urllib.error.HTTPError:
    """Build an HTTPError with a real Message instance to satisfy typeshed."""
    return urllib.error.HTTPError(url, code, msg, email.message.Message(), None)


# --- Extraction tests -------------------------------------------------------

class TestExtractArxiv:
    def test_extracts_classic_id(self):
        claims = extract_claims("As shown in arXiv:2401.12345 we observe...")
        ids = [c.target for c in claims if c.kind == ClaimKind.ARXIV]
        assert ids == ["2401.12345"]

    def test_extracts_5digit_suffix(self):
        claims = extract_claims("see arXiv:2024.99999v2 for details")
        ids = [c.target for c in claims if c.kind == ClaimKind.ARXIV]
        assert ids == ["2024.99999"]

    def test_does_not_extract_garbage(self):
        claims = extract_claims("arXiv: not.a.real.id should not match")
        assert not any(c.kind == ClaimKind.ARXIV for c in claims)


class TestExtractRfc:
    def test_extracts_basic_rfc(self):
        claims = extract_claims("compliant with RFC 9999 and RFC-2119")
        nums = sorted(c.target for c in claims if c.kind == ClaimKind.RFC)
        assert "9999" in nums and "2119" in nums

    def test_does_not_extract_long_numbers(self):
        # 6+ digits should not match — RFCs are at most 5
        claims = extract_claims("see RFC 1234567")
        assert not any(c.kind == ClaimKind.RFC and c.target == "1234567" for c in claims)


class TestExtractGithubUser:
    def test_reviewed_by_login(self):
        claims = extract_claims("Reviewed by @torvalds for correctness.")
        logins = [c.target for c in claims if c.kind == ClaimKind.GITHUB_USER]
        assert logins == ["torvalds"]

    def test_approved_by_login(self):
        claims = extract_claims("approved by @gvanrossum")
        logins = [c.target for c in claims if c.kind == ClaimKind.GITHUB_USER]
        assert logins == ["gvanrossum"]

    def test_review_without_at_does_not_match(self):
        claims = extract_claims("reviewed by John Smith")
        assert not any(c.kind == ClaimKind.GITHUB_USER for c in claims)


class TestExtractAuditFirm:
    def test_extracts_firm(self):
        claims = extract_claims("audited by NCC Group, Q3 2024.")
        firms = [c.target for c in claims if c.kind == ClaimKind.AUDIT_FIRM]
        assert firms and "NCC Group" in firms[0]

    def test_lowercase_does_not_match(self):
        claims = extract_claims("audited by hand thoroughly")
        assert not any(c.kind == ClaimKind.AUDIT_FIRM for c in claims)


class TestExtractInstitution:
    def test_extracts_institution(self):
        claims = extract_claims("Originally derived from MIT 6.858 lecture notes")
        insts = [c.target for c in claims if c.kind == ClaimKind.INSTITUTION]
        assert insts and "MIT" in insts[0]


class TestExtractCredential:
    def test_extracts_credential(self):
        claims = extract_claims("Maintained by Dr. Jane Doe")
        creds = [c.target for c in claims if c.kind == ClaimKind.CREDENTIAL]
        assert creds == ["Dr. Jane Doe"]


# --- Verifier tests (mocked HTTP) ------------------------------------------

class _MockResponse:
    def __init__(self, status, body=b""):
        self._status = status
        self._body = body
    def __enter__(self): return self
    def __exit__(self, *_args): return False
    def getcode(self): return self._status
    def read(self): return self._body


class TestVerifyArxiv:
    def test_invalid_id_format(self):
        v, _ = verify_arxiv("not-an-id")
        assert v == Verdict.UNVERIFIED

    def test_verified_when_entry_present(self):
        body = b"<entry><title>A Real Paper</title></entry>"
        with patch("authority_verifier._HTTP_OPENER.open",
                   return_value=_MockResponse(200, body)):
            v, detail = verify_arxiv("2401.12345")
        assert v == Verdict.VERIFIED
        assert "A Real Paper" in detail

    def test_fabricated_when_no_entry(self):
        body = b"<feed><totalresults>0</totalresults></feed>"
        with patch("authority_verifier._HTTP_OPENER.open",
                   return_value=_MockResponse(200, body)):
            v, _ = verify_arxiv("2401.99999")
        assert v == Verdict.FABRICATED

    def test_unverified_on_network_error(self):
        with patch(
            "authority_verifier._HTTP_OPENER.open",
            side_effect=urllib.error.URLError("offline"),
        ):
            v, _ = verify_arxiv("2401.12345")
        assert v == Verdict.UNVERIFIED


class TestVerifyRfc:
    def test_invalid_number(self):
        v, _ = verify_rfc("abc")
        assert v == Verdict.UNVERIFIED

    def test_verified_on_200(self):
        with patch("authority_verifier._HTTP_OPENER.open",
                   return_value=_MockResponse(200)):
            v, _ = verify_rfc("2119")
        assert v == Verdict.VERIFIED

    def test_fabricated_on_404(self):
        err = _http_error("u", 404, "not found")
        with patch("authority_verifier._HTTP_OPENER.open", side_effect=err):
            v, _ = verify_rfc("99999")
        assert v == Verdict.FABRICATED

    def test_unverified_on_other_http(self):
        err = _http_error("u", 503, "down")
        with patch("authority_verifier._HTTP_OPENER.open", side_effect=err):
            v, _ = verify_rfc("2119")
        assert v == Verdict.UNVERIFIED


class TestVerifyGithub:
    def test_verified(self):
        body = json.dumps({"public_repos": 50, "followers": 1234}).encode()
        with patch("authority_verifier._HTTP_OPENER.open",
                   return_value=_MockResponse(200, body)):
            v, detail = verify_github_user("torvalds")
        assert v == Verdict.VERIFIED
        assert "1234" in detail

    def test_fabricated_on_404(self):
        err = _http_error("u", 404, "not found")
        with patch("authority_verifier._HTTP_OPENER.open", side_effect=err):
            v, _ = verify_github_user("definitely-not-a-real-account-12345")
        assert v == Verdict.FABRICATED

    def test_unverified_on_invalid_login(self):
        v, _ = verify_github_user("not valid login!!")
        assert v == Verdict.UNVERIFIED

    def test_unverified_on_invalid_json(self):
        with patch("authority_verifier._HTTP_OPENER.open",
                   return_value=_MockResponse(200, b"<html>")):
            v, _ = verify_github_user("torvalds")
        assert v == Verdict.UNVERIFIED


class TestUnverifiableKinds:
    def test_audit_firm_always_unverified(self):
        v, detail = verify_audit_firm("NCC Group")
        assert v == Verdict.UNVERIFIED
        assert "manual review" in detail

    def test_institution_always_unverified(self):
        v, _ = verify_institution("MIT 6.858")
        assert v == Verdict.UNVERIFIED

    def test_credential_always_unverified(self):
        v, _ = verify_credential("Dr. Jane Doe")
        assert v == Verdict.UNVERIFIED


# --- Aggregator tests -------------------------------------------------------

class TestVerifyClaims:
    def test_all_unverified_when_network_disabled(self):
        claims = extract_claims("see arXiv:2401.12345 and @torvalds and RFC 2119")
        results = verify_claims(claims, network_enabled=False)
        assert len(results) == len(claims) > 0
        for r in results:
            assert r.verdict == Verdict.UNVERIFIED

    def test_dispatch_runs_when_network_enabled(self):
        with patch(
            "authority_verifier._HTTP_OPENER.open",
            side_effect=urllib.error.URLError("offline"),
        ):
            results = verify_claims(
                extract_claims("RFC 2119"),
                network_enabled=True,
            )
        # network failures are fail-open → UNVERIFIED, not FABRICATED
        assert all(r.verdict == Verdict.UNVERIFIED for r in results)


class TestAuditText:
    def test_empty_text_returns_zero_claims(self):
        report = audit_text("", network_enabled=False)
        assert report["claim_count"] == 0
        assert report["summary"] == {"verified": 0, "unverified": 0, "fabricated": 0}

    def test_summary_counts_match_results(self):
        text = "see arXiv:2401.12345 and reviewed by @torvalds and RFC 2119"
        report = audit_text(text, network_enabled=False)
        s = report["summary"]
        assert s["unverified"] == report["claim_count"]
        assert sum(s.values()) == report["claim_count"]

    def test_report_is_json_serializable(self):
        report = audit_text("audited by NCC Group", network_enabled=False)
        # round-trip through JSON to catch any non-serializable field
        payload = json.dumps(report)
        decoded = json.loads(payload)
        assert decoded["claim_count"] >= 1


# --- Network-disabled invariant --------------------------------------------

class TestNeverFabricatedWithoutNetwork:
    """The strongest invariant of the verifier: it must never claim
    fabricated when the network is disabled. False-FABRICATED is the
    high-cost error this module exists to avoid."""

    def test_no_fabricated_verdicts_offline(self):
        text = (
            "arXiv:2401.12345  RFC 2119  reviewed by @torvalds "
            "audited by NCC Group  derived from MIT 6.858  "
            "Maintained by Dr. Jane Doe"
        )
        report = audit_text(text, network_enabled=False)
        assert report["summary"]["fabricated"] == 0
