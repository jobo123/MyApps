"""Shadow-mode audit reporting and human-override feedback loop."""

from __future__ import annotations

from collections import Counter
from typing import Any

from triage.actions import plan_action
from triage.config import LABEL_BY_EMAIL_TYPE, SPECIAL_LABELS, TriageConfig
from triage.gmail_client import GmailClientProtocol
from triage.state_store import StateStore


def build_shadow_audit(store: StateStore, config: TriageConfig) -> dict[str, Any]:
    """Summarize dry-run predictions so reviewers can inspect P1_Urgent and spam candidates before live rollout."""
    items = store.get_classifications_for_action(
        prompt_version=config.prompt_version,
        rule_version=config.rule_version,
        limit=500,
    )
    by_type = Counter(i["email_type"] for i in items)
    by_priority = Counter(i["priority"] for i in items)
    by_source = Counter(i["source"] for i in items)
    spam_candidates = [i for i in items if i["is_spam_candidate"]]
    p1_urgent = [i for i in items if i["priority"] == "P1_Urgent"]
    low_confidence = [
        i for i in items if float(i["confidence"]) < config.confidence_threshold
    ]

    avg_conf = (
        round(sum(float(i["confidence"]) for i in items) / len(items), 4)
        if items
        else 0.0
    )

    return {
        "total_classified": len(items),
        "average_confidence": avg_conf,
        "by_email_type": dict(by_type),
        "by_priority": dict(by_priority),
        "by_source": dict(by_source),
        "spam_candidates_count": len(spam_candidates),
        "p1_urgent_count": len(p1_urgent),
        "needs_review_count": len(low_confidence),
        "p1_urgent_samples": p1_urgent[:25],
        "spam_candidate_samples": spam_candidates[:25],
        "low_confidence_samples": low_confidence[:25],
    }


def detect_override(
    *,
    classification: dict[str, Any],
    observed_labels: list[str],
    config: TriageConfig,
) -> tuple[bool, str, str]:
    """Compare predicted triage labels/inbox placement against current observed Gmail labels."""
    planned = plan_action(classification, config)
    obs_set = set(observed_labels)
    predicted_type = classification["email_type"]
    predicted_priority = classification["priority"]
    predicted_spam = bool(classification["is_spam_candidate"])

    # Map category label names back to email types
    label_to_type = {v: k for k, v in LABEL_BY_EMAIL_TYPE.items()}
    observed_triage_types = [label_to_type[l] for l in observed_labels if l in label_to_type]

    # 1. Predicted spam quarantine, but user moved back to INBOX or removed Review-Spam
    if planned.applied_action == "quarantine_review_spam":
        if "INBOX" in obs_set and SPECIAL_LABELS["review_spam"] not in obs_set:
            return (
                True,
                "spam_false_positive",
                "User restored message to INBOX and removed Triage/Review-Spam.",
            )

    # 2. Predicted non-spam, but user moved into SPAM or Triage/Review-Spam
    if not predicted_spam and (
        "SPAM" in obs_set or SPECIAL_LABELS["review_spam"] in obs_set
    ):
        return (
            True,
            "spam_false_negative",
            "User manually marked message as spam or moved it to Triage/Review-Spam.",
        )

    # 3. Priority downgrade: predicted P1_Urgent, but user removed Triage/P1-Urgent and archived
    if predicted_priority == "P1_Urgent":
        if (
            SPECIAL_LABELS["p1_urgent"] not in obs_set
            and "INBOX" not in obs_set
            and len(obs_set) > 0
        ):
            return (
                True,
                "priority_downgrade",
                "User archived P1_Urgent item without retaining urgent label.",
            )

    # 4. Priority upgrade: predicted P3_Low or Newsletter, but user starred/marked IMPORTANT or Actionable
    if predicted_priority == "P3_Low" and (
        "STARRED" in obs_set
        or SPECIAL_LABELS["p1_urgent"] in obs_set
        or "Triage/Actionable" in obs_set
    ):
        return (
            True,
            "priority_upgrade",
            "User escalated low-priority message via Starred, P1-Urgent, or Actionable label.",
        )

    # 5. Category override: user applied a different Triage/* category label
    if observed_triage_types and predicted_type not in observed_triage_types:
        return (
            True,
            "category_override",
            f"Predicted {predicted_type}, user applied {', '.join(observed_triage_types)}.",
        )

    # 6. Needs-Review resolved by user
    if planned.applied_action == "route_needs_review" and observed_triage_types:
        return (
            True,
            "review_resolved",
            f"User resolved Needs-Review to {', '.join(observed_triage_types)}.",
        )

    return (
        False,
        "matched",
        "Observed Gmail labels align with pipeline prediction.",
    )


def evaluate_feedback_loop(
    *,
    store: StateStore,
    gmail: GmailClientProtocol | None,
    config: TriageConfig,
    refresh_from_gmail: bool = True,
) -> dict[str, Any]:
    """
    Fetch current Gmail labels (when refresh_from_gmail=True) and compare against stored predictions
    to capture manual user overrides in DuckDB feedback table.
    """
    snapshot = store.get_dashboard_snapshot()
    messages = snapshot["messages"]

    id_to_name: dict[str, str] = {}
    if refresh_from_gmail and gmail is not None:
        label_map = gmail.list_labels()
        id_to_name = {v: k for k, v in label_map.items()}

    evaluated = 0
    overrides = 0
    override_breakdown: Counter[str] = Counter()
    records: list[dict[str, Any]] = []

    for msg in messages:
        cls = msg.get("classification")
        if not cls:
            continue

        observed_labels = list(msg.get("gmail_label_ids") or [])
        if refresh_from_gmail and gmail is not None:
            try:
                live_msg = gmail.get_message(msg["message_id"])
                raw_ids = list(live_msg.get("labelIds") or [])
                observed_labels = [id_to_name.get(lid, lid) for lid in raw_ids]
                store.update_message_labels(msg["message_id"], observed_labels)
            except Exception:
                # Keep last observed labels if a message was deleted externally
                pass

        cls_with_ids = {
            **cls,
            "message_id": msg["message_id"],
            "thread_id": msg["thread_id"],
        }
        planned = plan_action(cls_with_ids, config)
        is_override, override_type, notes = detect_override(
            classification=cls_with_ids,
            observed_labels=observed_labels,
            config=config,
        )

        store.upsert_feedback(
            message_id=msg["message_id"],
            thread_id=msg["thread_id"],
            predicted_email_type=cls["email_type"],
            predicted_priority=cls["priority"],
            predicted_spam=cls["is_spam_candidate"],
            predicted_labels=planned.labels_to_add,
            observed_gmail_labels=observed_labels,
            inferred_override_type=override_type,
            override_detected=is_override,
            notes=notes,
        )

        evaluated += 1
        if is_override:
            overrides += 1
        override_breakdown[override_type] += 1
        records.append(
            {
                "message_id": msg["message_id"],
                "subject": msg["subject"],
                "predicted_email_type": cls["email_type"],
                "predicted_priority": cls["priority"],
                "predicted_labels": planned.labels_to_add,
                "observed_labels": observed_labels,
                "override_detected": is_override,
                "inferred_override_type": override_type,
                "notes": notes,
            }
        )

    agreement_rate = (
        round((evaluated - overrides) / evaluated, 4) if evaluated else 1.0
    )
    return {
        "shadow_audit": build_shadow_audit(store, config),
        "feedback_summary": {
            "evaluated_count": evaluated,
            "overrides_detected": overrides,
            "agreement_rate": agreement_rate,
            "override_breakdown": dict(override_breakdown),
        },
        "records": records,
    }
