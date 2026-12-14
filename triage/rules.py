"""Deterministic pre-LLM routing rules using headers, allowlists/blocklists, and alert patterns."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from triage.config import TriageConfig


@dataclass(frozen=True)
class RuleDecision:
    rule_name: str
    email_type: str
    priority: str
    is_spam_candidate: bool
    confidence: float
    rationale: str


_URGENT_SECURITY_RE = re.compile(
    r"(?i)\b(critical|sev1|sev-1|p0|p1|outage|down|breach|unauthorized|suspicious sign-in|"
    r"2fa disabled|mfa disabled|password reset|credential|incident triggered|certificate expir)\b"
)
_CAREER_AMBIGUOUS_RE = re.compile(
    r"(?i)\b(interview|offer|recruiter|hiring|compensation|onsite|technical screen|candidate)\b"
)
_PAYMENT_FAILURE_RE = re.compile(
    r"(?i)\b(payment failed|past due|card declined|action required|suspended|overdue)\b"
)
_RECEIPT_RE = re.compile(
    r"(?i)\b(receipt|invoice|order confirmation|payment received|billing statement|trip receipt)\b"
)
_SPAM_BAIT_RE = re.compile(
    r"(?i)\b(claim your prize|crypto airdrop|guaranteed 10x|seo backlinks|unclaimed wire|"
    r"act within 2 hours or forfeit|offshore dev team at \$5/hr|100% guaranteed roi)\b"
)
_MARKETING_PROMO_RE = re.compile(
    r"(?i)\b(unsubscribe|weekly digest|webinar|flash sale|% off|newsletter|product update|"
    r"top \d+ trends|black friday|limited time)\b"
)


def _header_lower(headers: dict[str, str], key: str) -> str:
    target = key.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v.lower()
    return ""


def evaluate_deterministic_rules(
    message: dict[str, Any],
    config: TriageConfig,
) -> RuleDecision | None:
    """
    Apply deterministic rules before calling the LLM classifier.
    Returns RuleDecision when unambiguous, or None to defer to the structured LLM.
    """
    sender_email = (message.get("sender_email") or "").lower().strip()
    sender_domain = (message.get("sender_domain") or "").lower().strip()
    subject = message.get("subject") or ""
    body = message.get("cleaned_body") or ""
    headers: dict[str, str] = message.get("raw_headers") or {}
    combined_text = f"{subject}\n{body[:1200]}"

    # 1. Explicit blocklist or unambiguous spam bait
    if (
        sender_email in config.blocked_senders
        or sender_domain in config.blocked_domains
        or _SPAM_BAIT_RE.search(combined_text)
    ):
        return RuleDecision(
            rule_name="blocklist_spam_bait",
            email_type="Newsletter/Promo",
            priority="P3_Low",
            is_spam_candidate=True,
            confidence=0.96,
            rationale="Matched blocked sender/domain or deterministic spam-bait pattern.",
        )

    # 2. VIP allowlist (unless automated receipt)
    if (
        sender_email in config.vip_senders
        or sender_domain in config.vip_domains
    ) and not _RECEIPT_RE.search(subject):
        return RuleDecision(
            rule_name="vip_sender_allowlist",
            email_type="Actionable",
            priority="P1_Urgent",
            is_spam_candidate=False,
            confidence=0.95,
            rationale="Sender matched VIP allowlist and requires prompt human attention.",
        )

    # 3. Deterministic infrastructure / security alert senders
    if sender_domain in config.alert_domains:
        # Check if it's a marketing webinar from a vendor domain vs real alert
        if _header_lower(headers, "list-unsubscribe") and _MARKETING_PROMO_RE.search(
            subject
        ):
            return None  # Let LLM disambiguate vendor marketing vs alert
        is_urgent = bool(_URGENT_SECURITY_RE.search(combined_text))
        return RuleDecision(
            rule_name="monitoring_security_alert",
            email_type="Alerts/Logs",
            priority="P1_Urgent" if is_urgent else "P2_Normal",
            is_spam_candidate=False,
            confidence=0.94,
            rationale="Matched trusted infrastructure or security monitoring sender domain.",
        )

    # 4. Verified receipts/billing senders
    if sender_domain in config.receipt_domains and (
        _RECEIPT_RE.search(subject) or _PAYMENT_FAILURE_RE.search(combined_text)
    ):
        is_failure = bool(_PAYMENT_FAILURE_RE.search(combined_text))
        return RuleDecision(
            rule_name="verified_billing_receipt",
            email_type="Receipts/Finance",
            priority="P2_Normal" if is_failure else "P3_Low",
            is_spam_candidate=False,
            confidence=0.93,
            rationale=(
                "Payment failure notice from verified billing domain."
                if is_failure
                else "Routine receipt or invoice from verified billing domain."
            ),
        )

    # 5. Unambiguous bulk newsletters via List-Unsubscribe + Precedence: bulk/list
    list_unsub = _header_lower(headers, "list-unsubscribe")
    precedence = _header_lower(headers, "precedence")
    auto_submitted = _header_lower(headers, "auto-submitted")
    is_bulk = precedence in {"bulk", "list", "junk"} or auto_submitted == "auto-generated"

    # Never shortcut bulk rule if it looks like security alert, payment issue, or active recruiting
    if list_unsub and is_bulk:
        if (
            _URGENT_SECURITY_RE.search(combined_text)
            or _PAYMENT_FAILURE_RE.search(combined_text)
            or _CAREER_AMBIGUOUS_RE.search(combined_text)
        ):
            return None
        return RuleDecision(
            rule_name="bulk_list_unsubscribe_newsletter",
            email_type="Newsletter/Promo",
            priority="P3_Low",
            is_spam_candidate=False,
            confidence=0.92,
            rationale="Bulk mailing headers (List-Unsubscribe and Precedence) without urgent signals.",
        )

    return None
