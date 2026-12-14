"""Unit and integration tests for the modular Python Gmail triage pipeline."""

from __future__ import annotations

import base64
from pathlib import Path

from triage.actions import execute_actions, plan_action
from triage.cleaner import clean_gmail_message, scrub_pii, strip_quoted_replies
from triage.config import TriageConfig
from triage.evaluator import detect_override, evaluate_feedback_loop
from triage.gmail_client import SandboxGmailClient
from triage.rules import evaluate_deterministic_rules
from triage.state_store import StateStore


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def test_cleaner_prefers_plain_strips_quotes_and_scrubs_pii() -> None:
    raw = {
        "id": "m_1",
        "threadId": "t_1",
        "internalDate": "1734130000000",
        "labelIds": ["INBOX", "UNREAD"],
        "snippet": "Your verification code is 482910",
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "From", "value": "Security <no-reply@example.com>"},
                {"name": "Subject", "value": "Sign-in OTP 482910"},
            ],
            "parts": [
                {
                    "mimeType": "text/plain",
                    "body": {
                        "data": _b64(
                            "Use verification code: 482910.\n"
                            "Call 415-555-0192 or use Bearer eyJhbGciOiJIUzI1NiJ9.abc123.\n"
                            "Account Number: 882716455.\n\n"
                            "On Mon, Dec 12, 2026, Alice wrote:\n> Old thread text"
                        )
                    },
                },
                {
                    "mimeType": "text/html",
                    "body": {"data": _b64("<html><body><p>HTML fallback</p></body></html>")},
                },
            ],
        },
    }

    cleaned = clean_gmail_message(raw, max_body_chars=4000)
    assert "HTML fallback" not in cleaned.cleaned_body
    assert "Old thread text" not in cleaned.cleaned_body
    assert "482910" not in cleaned.cleaned_body
    assert "415-555-0192" not in cleaned.cleaned_body
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned.cleaned_body
    assert "882716455" not in cleaned.cleaned_body
    assert "[REDACTED_OTP]" in cleaned.cleaned_body
    assert "[REDACTED_PHONE]" in cleaned.cleaned_body
    assert "[REDACTED_TOKEN]" in cleaned.cleaned_body
    assert "[REDACTED_ACCOUNT]" in cleaned.cleaned_body
    assert cleaned.pii_redactions_count >= 4


def test_strip_quoted_replies_preserves_top_content() -> None:
    body = "Yes, let's ship Friday.\n\n-----Original Message-----\nFrom: Bob\n> Quoted"
    out = strip_quoted_replies(body)
    assert "Yes, let's ship Friday." in out
    assert "Original Message" not in out


def test_scrub_pii_preserves_dates() -> None:
    text, count, types = scrub_pii("Meeting scheduled for 2026-12-13 at 10:00 AM.")
    assert count == 0
    assert types == []
    assert "2026-12-13" in text


def test_deterministic_rules_routing_and_ambiguity() -> None:
    cfg = TriageConfig()

    vip = evaluate_deterministic_rules(
        {
            "sender_email": "ceo@acme-corp.example",
            "sender_domain": "acme-corp.example",
            "subject": "Need signoff",
            "cleaned_body": "Please review.",
            "raw_headers": {},
        },
        cfg,
    )
    assert vip is not None
    assert vip.email_type == "Actionable"
    assert vip.priority == "P1_Urgent"

    bulk = evaluate_deterministic_rules(
        {
            "sender_email": "digest@substack.com",
            "sender_domain": "substack.com",
            "subject": "Weekly Tech Digest",
            "cleaned_body": "Read articles.",
            "raw_headers": {"List-Unsubscribe": "<https://x>", "Precedence": "bulk"},
        },
        cfg,
    )
    assert bulk is not None
    assert bulk.email_type == "Newsletter/Promo"
    assert bulk.priority == "P3_Low"

    ambiguous_recruiter = evaluate_deterministic_rules(
        {
            "sender_email": "recruiter@stripe.com",
            "sender_domain": "stripe.com",
            "subject": "Final Offer Details",
            "cleaned_body": "Please respond by Friday.",
            "raw_headers": {},
        },
        cfg,
    )
    assert ambiguous_recruiter is None  # Defers to LLM


def test_safe_actions_and_idempotency(tmp_path: Path) -> None:
    cfg = TriageConfig(db_path=tmp_path / "test.duckdb")
    sandbox = SandboxGmailClient()

    with StateStore(cfg.db_path) as store:
        store.upsert_message(
            message_id="sbx_006",
            thread_id="thr_006",
            account_id="sandbox",
            internal_date_ms=1734130000000,
            sender="Growth Hacks <growth-hacks@cold-outreach-blast.example>",
            sender_email="growth-hacks@cold-outreach-blast.example",
            sender_domain="cold-outreach-blast.example",
            subject="Unlock 10x Leads",
            snippet="Cold blast",
            cleaned_body="Offshore dev team",
            raw_headers={},
            gmail_label_ids=["INBOX", "UNREAD"],
            pii_redactions_count=0,
            pii_types=[],
        )
        store.upsert_classification(
            message_id="sbx_006",
            thread_id="thr_006",
            source="rule",
            rule_name="blocklist_spam_bait",
            email_type="Newsletter/Promo",
            priority="P3_Low",
            is_spam_candidate=True,
            confidence=0.96,
            rationale="Matched spam pattern.",
            prompt_version=cfg.prompt_version,
            rule_version=cfg.rule_version,
            model_version="deterministic_rules",
        )

        # Low confidence routes to Needs-Review
        low_plan = plan_action(
            {
                "message_id": "m_low",
                "thread_id": "t_low",
                "email_type": "Actionable",
                "priority": "P2_Normal",
                "is_spam_candidate": False,
                "confidence": 0.72,
            },
            cfg,
        )
        assert low_plan.applied_action == "route_needs_review"
        assert low_plan.labels_to_add == ["Triage/Needs-Review"]
        assert low_plan.labels_to_remove == []

        # Dry run does not mutate sandbox labels
        dry = execute_actions(store=store, gmail=None, config=cfg, mode="dry_run")
        assert dry["counts"]["simulated_dry_run"] == 1
        assert "INBOX" in sandbox.get_message("sbx_006")["labelIds"]

        # First live run applies Triage/Review-Spam and removes INBOX
        live1 = execute_actions(store=store, gmail=sandbox, config=cfg, mode="live")
        assert live1["counts"]["executed_live"] == 1
        assert "Triage/Review-Spam" in sandbox.get_message("sbx_006")["labelIds"]
        assert "INBOX" not in sandbox.get_message("sbx_006")["labelIds"]

        # Second live run is idempotent noop
        live2 = execute_actions(store=store, gmail=sandbox, config=cfg, mode="live")
        assert live2["counts"]["executed_live"] == 0
        assert live2["counts"]["skipped_idempotent"] == 1


def test_evaluator_detects_human_override(tmp_path: Path) -> None:
    cfg = TriageConfig(db_path=tmp_path / "eval.duckdb")
    override, kind, _ = detect_override(
        classification={
            "message_id": "m1",
            "thread_id": "t1",
            "email_type": "Newsletter/Promo",
            "priority": "P3_Low",
            "is_spam_candidate": True,
            "confidence": 0.92,
        },
        observed_labels=["INBOX", "IMPORTANT"],
        config=cfg,
    )
    assert override is True
    assert kind == "spam_false_positive"

    with StateStore(cfg.db_path) as store:
        store.upsert_message(
            message_id="m1",
            thread_id="t1",
            account_id="sandbox",
            internal_date_ms=1734130000000,
            sender="sender@example.com",
            sender_email="sender@example.com",
            sender_domain="example.com",
            subject="Test",
            snippet="Test",
            cleaned_body="Test",
            raw_headers={},
            gmail_label_ids=["INBOX", "Triage/Actionable"],
            pii_redactions_count=0,
            pii_types=[],
        )
        store.upsert_classification(
            message_id="m1",
            thread_id="t1",
            source="llm",
            rule_name=None,
            email_type="Newsletter/Promo",
            priority="P3_Low",
            is_spam_candidate=False,
            confidence=0.88,
            rationale="Looked promotional.",
            prompt_version=cfg.prompt_version,
            rule_version=cfg.rule_version,
            model_version=cfg.model_version,
        )
        res = evaluate_feedback_loop(
            store=store, gmail=None, config=cfg, refresh_from_gmail=False
        )
        assert res["feedback_summary"]["overrides_detected"] == 1
        assert res["feedback_summary"]["agreement_rate"] == 0.0
