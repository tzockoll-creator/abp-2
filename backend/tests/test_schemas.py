"""Unit tests for Pydantic schemas, quote verification, and LinkedIn note clamping."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.pipeline.classifier import clamp_linkedin_note, verify_and_anchor_quote
from app.schemas import (
    BatchSignalEvaluation,
    PainQueryPlan,
    ScanCreateRequest,
    SignalEvaluation,
)


def test_pain_query_plan_schema_parses_and_trims() -> None:
    raw_json = """
    {
      "search_queries": [" \\"freight\\" (\\"manual\\" OR \\"spreadsheet\\") ", "\\"three-way match\\""],
      "pain_indicators": ["Manual freight audit", "Spreadsheet exception tracking", "SLA misses"],
      "ideal_personas": ["VP of Supply Chain", "Corporate Controller"],
      "exclude_vendor_terms": ["book a demo", "freight tech founder"]
    }
    """
    parsed = PainQueryPlan.model_validate_json(raw_json)
    assert parsed.search_queries[0] == '"freight" ("manual" OR "spreadsheet")'
    assert len(parsed.pain_indicators) == 3
    assert len(parsed.ideal_personas) == 2
    assert len(parsed.exclude_vendor_terms) == 2


def test_signal_evaluation_enforces_confidence_bounds_and_persona_fields() -> None:
    valid = SignalEvaluation(
        is_relevant=True,
        confidence=0.91,
        signal_type="Active Evaluation",
        reasoning="Buyer stated they are shortlisting vendors this month.",
        evidence_quote="Putting together our shortlist of workflow automation vendors this month",
        suggested_angle="Hi Elena, saw your comment on workflow automation vendors...",
        linkedin_note="Hi Elena — saw your note on evaluating workflow automation tools. Would love to connect!",
        author_role_fit="Champion",
        inferred_title="Director of Revenue Operations",
        inferred_company="Gulf Coast Logistics",
        persona_rationale="Owns back-office workflow automation and vendor evaluation.",
    )
    assert valid.confidence == 0.91
    assert valid.author_role_fit == "Champion"

    with pytest.raises(ValidationError):
        SignalEvaluation(
            is_relevant=True,
            confidence=1.4,
            signal_type="Active Evaluation",
            evidence_quote="quote",
            suggested_angle="angle",
        )


def test_batch_signal_evaluation_parses_structured_list() -> None:
    payload = """
    {
      "evaluations": [
        {
          "activity_urn": "urn:li:comment:123",
          "is_relevant": true,
          "confidence": 0.88,
          "signal_type": "Acute Workflow Pain",
          "reasoning": "Mentions manual spreadsheet matching.",
          "evidence_quote": "manually matching invoices across spreadsheets",
          "suggested_angle": "Reach out about automated three-way match.",
          "linkedin_note": "Hi Derek — resonated with your comment on three-way match automation!",
          "author_role_fit": "Decision Maker",
          "inferred_title": "Corporate Controller",
          "inferred_company": "Lone Star Distribution"
        }
      ]
    }
    """
    batch = BatchSignalEvaluation.model_validate_json(payload)
    assert len(batch.evaluations) == 1
    assert batch.evaluations[0].activity_urn == "urn:li:comment:123"
    assert batch.evaluations[0].inferred_company == "Lone Star Distribution"


def test_scan_create_request_supports_market_wide_single_and_book_of_business() -> None:
    # Market-wide (no account_name, no target_accounts)
    market_req = ScanCreateRequest(
        pitch_or_pain="Automating freight audit and shipment exception workflows",
        territory_or_focus="Texas",
    )
    assert market_req.resolved_target_accounts() == []
    assert market_req.resolved_display_account_name() == "Market-Wide · Texas"

    # Single legacy account_name + domain normalization
    single_req = ScanCreateRequest(
        account_name="  Flexport  ",
        account_domain="https://www.Flexport.com/careers",
        pitch_or_pain="Automating freight audit and shipment exception workflows",
    )
    assert single_req.resolved_target_accounts() == ["Flexport"]
    assert single_req.resolved_display_account_name() == "Flexport"
    assert single_req.account_domain == "flexport.com"

    # Book of business (deduplicates case-insensitively and strips legal suffixes/junk)
    bob_req = ScanCreateRequest(
        pitch_or_pain="Automating freight audit and shipment exception workflows",
        target_accounts=[
            "Academy Sports",
            "Talen Energy Supply, LLC",
            "LLC",
            "BMC Software, Inc.",
            "academy sports",
            "Conifer Revenue Cycle So...",
        ],
        territory_or_focus="Texas",
    )
    assert bob_req.resolved_target_accounts() == [
        "Academy Sports",
        "Talen Energy Supply",
        "BMC Software",
        "Conifer Revenue Cycle So",
    ]
    assert bob_req.resolved_display_account_name() == "Texas (4 accounts)"


def test_verify_and_anchor_quote_ensures_verbatim_substring() -> None:
    source = (
        "Living this exact nightmare right now. Our ops team is still stitching together "
        "status updates from four portals and spreadsheets every morning."
    )
    exact_q, ok = verify_and_anchor_quote(
        source,
        "Our ops team is still stitching together status updates from four portals and spreadsheets every morning.",
    )
    assert ok is True
    assert exact_q in source

    repaired_q, ok_repaired = verify_and_anchor_quote(
        source,
        "Their operations crew combines updates from 4 portals in Excel daily.",
    )
    assert ok_repaired is True
    assert repaired_q in source


def test_clamp_linkedin_note_enforces_280_char_limit() -> None:
    long_note = "A" * 50 + " " + ("very long connection request message " * 10)
    clamped = clamp_linkedin_note(long_note, "Fallback", "Maya Patel")
    assert len(clamped) <= 280
    assert clamped.endswith("...")
