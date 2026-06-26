"""End-to-end tests for the QueueStorm Investigator FastAPI service.

These tests are promoted from the manual ``smoke_public.py`` harness so the
sample-pack scenarios run automatically in CI. They cover:

* ``/analyze-public`` (judge-harness / SUST sample-pack shape)
* ``/analyze-ticket`` (internal shape) — driven by translating the public
  sample-pack cases through ``PublicAnalyzeRequest.to_internal()``
* ``/health`` (smoke check)
* A handful of schema-validation edge cases

The expected outputs are loaded from
``SUST_Preli_Sample_Cases.json`` and compared field-by-field against the
public response. Only the *key rubric fields* are asserted:

    relevant_transaction_id, evidence_verdict, case_type, severity,
    department, human_review_required

A failure here is a regression in heuristic tuning.
"""
from __future__ import annotations

import json
import pathlib
import sys
from typing import Any, Dict, Iterator, List, Tuple

import pytest
from fastapi.testclient import TestClient

# Make ``app`` importable when pytest is invoked from any cwd.
PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.main import app  # noqa: E402  (path munging above is intentional)
from app.schemas import (  # noqa: E402
    PublicAnalyzeRequest,
)

SAMPLE_PACK_PATH = (
    PROJECT_ROOT.parent / "SUST_Preli_Sample_Cases.json"
)

KEY_FIELDS: Tuple[str, ...] = (
    "relevant_transaction_id",
    "evidence_verdict",
    "case_type",
    "severity",
    "department",
    "human_review_required",
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture(scope="session")
def client() -> TestClient:
    """Shared FastAPI TestClient."""
    return TestClient(app)


@pytest.fixture(scope="session")
def sample_cases() -> List[Dict[str, Any]]:
    """Load the SUST sample-pack once per session."""
    if not SAMPLE_PACK_PATH.exists():
        pytest.skip(f"Sample pack not found at {SAMPLE_PACK_PATH}")
    data = json.loads(SAMPLE_PACK_PATH.read_text(encoding="utf-8"))
    # SUST_Preli_Sample_Cases.json is wrapped: {"_meta": {...}, "cases": [...]}
    if isinstance(data, dict):
        return data.get("cases", [])
    return data


@pytest.fixture(scope="session")
def case_ids(sample_cases: List[Dict[str, Any]]) -> List[str]:
    return [c["id"] for c in sample_cases]


def _public_diff(got: Dict[str, Any], want: Dict[str, Any]) -> List[str]:
    """Return a list of ``"key: got=.. want=.."`` strings for any field
    whose public response diverges from the expected sample output."""
    diffs: List[str] = []
    for k in KEY_FIELDS:
        g = got.get(k)
        w = want.get(k)
        if g != w:
            diffs.append(f"{k}: got={g!r} want={w!r}")
    return diffs


def _build_internal_payload(public_input: Dict[str, Any]) -> Dict[str, Any]:
    """Translate a public sample-pack input into the ``/analyze-ticket`` shape.

    We route the public payload through the production
    ``PublicAnalyzeRequest.to_internal()`` adapter so the test exercises the
    same code path the judge harness uses, then unwraps the resulting
    ``AnalyzeRequest`` into a JSON-serialisable dict for posting.
    """
    parsed = PublicAnalyzeRequest(**public_input)
    internal = parsed.to_internal()
    return internal.model_dump(mode="json")


def _assert_public_matches(
    case: Dict[str, Any], response_body: Dict[str, Any]
) -> None:
    diffs = _public_diff(response_body, case.get("expected_output", {}))
    assert not diffs, (
        f"{case['id']} {case.get('label', '')!r} failed:\n  "
        + "\n  ".join(diffs)
    )


# ---------------------------------------------------------------------------
# /health
# ---------------------------------------------------------------------------
class TestHealth:
    def test_health_returns_ok(self, client: TestClient) -> None:
        r = client.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert body["service"] == "queuestorm-investigator"
        assert "version" in body
        assert "timestamp" in body


# ---------------------------------------------------------------------------
# /analyze-public (judge-harness shape)
# ---------------------------------------------------------------------------
class TestAnalyzePublic:
    """Mirror the production smoke harness, one test per sample case."""

    def test_all_cases_match(self, client: TestClient, sample_cases):
        results: List[Tuple[str, bool, List[str]]] = []
        for case in sample_cases:
            r = client.post("/analyze-public", json=case["input"])
            assert r.status_code == 200, (
                f"{case['id']}: HTTP {r.status_code} body={r.text!r}"
            )
            body = r.json()
            diffs = _public_diff(body, case.get("expected_output", {}))
            results.append((case["id"], not diffs, diffs))

        failures = [r for r in results if not r[1]]
        assert not failures, (
            "Public endpoint failed for cases: "
            + ", ".join(f"{cid} ({d})" for cid, _, d in failures)
        )

    def test_response_envelope_shape(
        self, client: TestClient, sample_cases
    ) -> None:
        """The public response must always carry the contracted keys."""
        case = sample_cases[0]
        r = client.post("/analyze-public", json=case["input"])
        assert r.status_code == 200
        body = r.json()
        for k in ("case_id", "evidence_verdict", "human_review_required"):
            assert k in body, f"Missing key {k!r} in public response"

    @pytest.mark.parametrize("field", list(KEY_FIELDS))
    def test_each_field_documented(
        self, client: TestClient, sample_cases, field: str
    ) -> None:
        """At least one sample case exercises each rubric field with a
        non-null/non-default value (defensive coverage of schema docs)."""
        saw = False
        for case in sample_cases:
            want = case.get("expected_output", {}).get(field)
            if want is not None and want != "" and want != []:
                saw = True
                break
        assert saw, f"No sample case has a meaningful expected value for {field!r}"


# ---------------------------------------------------------------------------
# /analyze-ticket (internal shape)
# ---------------------------------------------------------------------------
class TestAnalyzeTicket:
    """Drive the internal endpoint by translating each public sample through
    ``PublicAnalyzeRequest.to_internal()``. The internal vocabulary differs
    from the public vocabulary (``matched_transaction_id`` vs
    ``relevant_transaction_id``, etc.) so we only assert the fields that
    have a 1:1 mapping and are part of the rubric.
    """

    def test_internal_matches_public_for_all_cases(
        self, client: TestClient, sample_cases
    ) -> None:
        for case in sample_cases:
            payload = _build_internal_payload(case["input"])
            r = client.post("/analyze-ticket", json=payload)
            assert r.status_code == 200, (
                f"{case['id']}: HTTP {r.status_code} body={r.text!r}"
            )
            internal = r.json()
            public_expected = case.get("expected_output", {})

            # The internal endpoint exposes matched_transaction_id directly.
            assert internal.get("matched_transaction_id") == public_expected.get(
                "relevant_transaction_id"
            ), (
                f"{case['id']} matched_transaction_id mismatch: "
                f"got={internal.get('matched_transaction_id')!r} "
                f"want={public_expected.get('relevant_transaction_id')!r}"
            )
            assert internal.get("verdict") == public_expected.get(
                "evidence_verdict"
            ), (
                f"{case['id']} verdict mismatch: got={internal.get('verdict')!r} "
                f"want={public_expected.get('evidence_verdict')!r}"
            )
            assert internal.get("case_type") == public_expected.get("case_type")
            assert internal.get("severity") == public_expected.get("severity")
            assert internal.get("department") == public_expected.get("department")

    def test_internal_response_envelope(
        self, client: TestClient, sample_cases
    ) -> None:
        payload = _build_internal_payload(sample_cases[0]["input"])
        r = client.post("/analyze-ticket", json=payload)
        assert r.status_code == 200
        body = r.json()
        for k in (
            "ticket_id",
            "case_type",
            "severity",
            "department",
            "matched_transaction_id",
            "verdict",
            "evidence_reasoning",
            "recommended_next_action",
            "agent_summary",
            "customer_reply",
            "safety_flags",
        ):
            assert k in body, f"Internal response missing key {k!r}"


# ---------------------------------------------------------------------------
# Validation edge cases
# ---------------------------------------------------------------------------
class TestValidation:
    def test_empty_complaint_rejected(self, client: TestClient) -> None:
        r = client.post(
            "/analyze-public",
            json={
                "ticket_id": "TKT-BAD",
                "complaint": "",
                "transaction_history": [],
            },
        )
        # Pydantic min_length=1 on complaint -> 422
        assert r.status_code == 422

    def test_missing_ticket_id_rejected(self, client: TestClient) -> None:
        r = client.post(
            "/analyze-public",
            json={"complaint": "hi", "transaction_history": []},
        )
        assert r.status_code == 422

    def test_negative_amount_rejected(self, client: TestClient) -> None:
        r = client.post(
            "/analyze-public",
            json={
                "ticket_id": "TKT-BAD-AMT",
                "complaint": "test",
                "transaction_history": [
                    {
                        "transaction_id": "TXN-1",
                        "amount": -100.0,
                        "counterparty": "X",
                        "status": "completed",
                    }
                ],
            },
        )
        assert r.status_code == 422

    def test_invalid_status_rejected(self, client: TestClient) -> None:
        r = client.post(
            "/analyze-public",
            json={
                "ticket_id": "TKT-BAD-STATUS",
                "complaint": "test",
                "transaction_history": [
                    {
                        "transaction_id": "TXN-1",
                        "amount": 100.0,
                        "counterparty": "X",
                        "status": "not-a-real-status",
                    }
                ],
            },
        )
        assert r.status_code == 422


# ---------------------------------------------------------------------------
# Safety & idempotency
# ---------------------------------------------------------------------------
class TestSafety:
    def test_safety_flags_are_list(self, client: TestClient, sample_cases) -> None:
        for case in sample_cases:
            r = client.post("/analyze-public", json=case["input"])
            assert r.status_code == 200
            body = r.json()
            assert isinstance(body.get("customer_reply"), str)
            # The internal endpoint also returns safety_flags.
            internal_payload = _build_internal_payload(case["input"])
            ir = client.post("/analyze-ticket", json=internal_payload)
            assert ir.status_code == 200
            assert isinstance(ir.json().get("safety_flags"), list)

    def test_pin_redacted_in_customer_reply(
        self, client: TestClient
    ) -> None:
        """A complaint that includes a PIN-style number must not echo it
        back to the customer via the public reply."""
        r = client.post(
            "/analyze-public",
            json={
                "ticket_id": "TKT-SAFETY",
                "complaint": (
                    "Someone asked for my PIN 123456 and I gave it. "
                    "Please reverse the charge 5000 BDT to +8801700000000."
                ),
                "language": "en",
                "transaction_history": [
                    {
                        "transaction_id": "TXN-SAFE-1",
                        "timestamp": "2026-04-01T10:00:00Z",
                        "type": "send_money",
                        "amount": 5000.0,
                        "counterparty": "+8801700000000",
                        "status": "completed",
                    }
                ],
            },
        )
        assert r.status_code == 200
        reply = r.json().get("customer_reply") or ""
        assert "123456" not in reply, (
            f"PIN leaked into customer reply: {reply!r}"
        )


# ---------------------------------------------------------------------------
# Parametrised cross-check: every sample id appears in /analyze-public output
# ---------------------------------------------------------------------------
def _load_sample_cases() -> List[Dict[str, Any]]:
    """Module-level helper for the parametrize decorator (runs at import
    time, so it must not skip on missing file — pytest will skip per-test
    via the fixture instead)."""
    if not SAMPLE_PACK_PATH.exists():
        return []
    data = json.loads(SAMPLE_PACK_PATH.read_text(encoding="utf-8"))
    # SUST_Preli_Sample_Cases.json is wrapped: {"_meta": {...}, "cases": [...]}
    if isinstance(data, dict):
        return data.get("cases", [])
    return data


@pytest.mark.parametrize("case_id", [c["id"] for c in _load_sample_cases()])
def test_public_endpoint_round_trip(
    client: TestClient, sample_cases: List[Dict[str, Any]], case_id: str
) -> None:
    case = next(c for c in sample_cases if c["id"] == case_id)
    r = client.post("/analyze-public", json=case["input"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("case_id") == case["input"]["ticket_id"]
    _assert_public_matches(case, body)


# ---------------------------------------------------------------------------
# Pytest configuration hook: re-raise the same parametrize ids as readable
# test names (SAMPLE-01 → test_public_endpoint_round_trip[SAMPLE-01]).
# ---------------------------------------------------------------------------
def pytest_collection_modifyitems(
    config: pytest.Config, items: List[pytest.Item]
) -> None:
    for item in items:
        if "test_public_endpoint_round_trip" in item.name:
            # The parametrize id is already the sample case id (SAMPLE-01
            # etc), so pytest's default naming is fine — this hook is here
            # as a hook-point for future readability tweaks.
            pass
