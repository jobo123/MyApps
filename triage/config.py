"""Configuration constants, thresholds, scopes, and version tags for Gmail triage."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


EMAIL_TYPES: tuple[str, ...] = (
    "Actionable",
    "Alerts/Logs",
    "Recruiter/Career",
    "Receipts/Finance",
    "Newsletter/Promo",
    "Other",
)

PRIORITY_TIERS: tuple[str, ...] = (
    "P1_Urgent",
    "P2_Normal",
    "P3_Low",
)

LABEL_BY_EMAIL_TYPE: dict[str, str] = {
    "Actionable": "Triage/Actionable",
    "Alerts/Logs": "Triage/Alerts-Logs",
    "Recruiter/Career": "Triage/Recruiter-Career",
    "Receipts/Finance": "Triage/Receipts-Finance",
    "Newsletter/Promo": "Triage/Newsletter-Promo",
    "Other": "Triage/Other",
}

SPECIAL_LABELS: dict[str, str] = {
    "p1_urgent": "Triage/P1-Urgent",
    "review_spam": "Triage/Review-Spam",
    "needs_review": "Triage/Needs-Review",
}

ALL_TRIAGE_LABELS: tuple[str, ...] = tuple(
    list(LABEL_BY_EMAIL_TYPE.values()) + list(SPECIAL_LABELS.values())
)


@dataclass(frozen=True)
class TriageConfig:
    """Central configuration for ingestion, cleaning, classification, and safe actions."""

    db_path: Path = field(
        default_factory=lambda: Path(
            os.environ.get("TRIAGE_DB_PATH", "data/triage_state.duckdb")
        )
    )
    gmail_scopes: tuple[str, ...] = (
        "https://www.googleapis.com/auth/gmail.modify",
    )
    inbox_query: str = field(
        default_factory=lambda: os.environ.get(
            "TRIAGE_INBOX_QUERY", "in:inbox is:unread"
        )
    )
    max_ingest_batch: int = int(os.environ.get("TRIAGE_MAX_INGEST_BATCH", "150"))
    max_body_chars: int = int(os.environ.get("TRIAGE_MAX_BODY_CHARS", "4000"))
    max_subject_chars: int = int(os.environ.get("TRIAGE_MAX_SUBJECT_CHARS", "240"))
    max_prompt_chars: int = int(os.environ.get("TRIAGE_MAX_PROMPT_CHARS", "4800"))

    confidence_threshold: float = float(
        os.environ.get("TRIAGE_CONFIDENCE_THRESHOLD", "0.85")
    )
    spam_confidence_threshold: float = float(
        os.environ.get("TRIAGE_SPAM_CONFIDENCE_THRESHOLD", "0.85")
    )
    archive_promo_confidence_threshold: float = float(
        os.environ.get("TRIAGE_ARCHIVE_PROMO_THRESHOLD", "0.90")
    )
    archive_low_priority_promos: bool = (
        os.environ.get("TRIAGE_ARCHIVE_PROMOS", "true").lower() == "true"
    )

    prompt_version: str = os.environ.get("TRIAGE_PROMPT_VERSION", "v1.2.0")
    rule_version: str = os.environ.get("TRIAGE_RULE_VERSION", "v1.1.0")
    model_version: str = os.environ.get("TRIAGE_MODEL_VERSION", "gemini-4-hydrogen")

    vip_senders: frozenset[str] = frozenset(
        {
            "ceo@acme-corp.example",
            "cto@acme-corp.example",
            "security@acme-corp.example",
            "incident-commander@acme-corp.example",
        }
    )
    vip_domains: frozenset[str] = frozenset({"acme-corp.example"})

    blocked_senders: frozenset[str] = frozenset(
        {
            "winner-claim@prize-vault-now.example",
            "growth-hacks@cold-outreach-blast.example",
        }
    )
    blocked_domains: frozenset[str] = frozenset(
        {
            "prize-vault-now.example",
            "cold-outreach-blast.example",
            "crypto-airdrop-claim.example",
        }
    )

    alert_domains: frozenset[str] = frozenset(
        {
            "pagerduty.com",
            "datadoghq.com",
            "sentry.io",
            "alerts.github.com",
            "cloudmonitoring.googleapis.com",
            "aws-alerts.amazonaws.com",
            "accounts.google.com",
        }
    )
    receipt_domains: frozenset[str] = frozenset(
        {
            "stripe.com",
            "uber.com",
            "receipts.uber.com",
            "billing.aws.amazon.com",
            "invoice.apple.com",
            "squareup.com",
        }
    )

    def ensure_dirs(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
