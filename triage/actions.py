"""Safe policy engine mapping classification decisions to non-destructive Gmail actions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from triage.config import LABEL_BY_EMAIL_TYPE, SPECIAL_LABELS, TriageConfig
from triage.gmail_client import GmailClientProtocol
from triage.state_store import StateStore


@dataclass(frozen=True)
class PlannedAction:
    message_id: str
    thread_id: str
    applied_action: str
    labels_to_add: list[str]
    labels_to_remove: list[str]
    confidence: float
    reason: str


def plan_action(
    classification: dict[str, Any],
    config: TriageConfig,
) -> PlannedAction:
    """
    Map (email_type, priority, is_spam_candidate, confidence) to a non-destructive action.
    Never deletes messages; quarantines spam to Triage/Review-Spam and gates automation on confidence.
    """
    msg_id = str(classification["message_id"])
    thread_id = str(classification["thread_id"])
    email_type = str(classification["email_type"])
    priority = str(classification["priority"])
    is_spam = bool(classification["is_spam_candidate"])
    confidence = float(classification["confidence"])

    # 1. Spam / clutter candidate gated by spam_confidence_threshold
    if is_spam:
        if confidence >= config.spam_confidence_threshold:
            return PlannedAction(
                message_id=msg_id,
                thread_id=thread_id,
                applied_action="quarantine_review_spam",
                labels_to_add=[SPECIAL_LABELS["review_spam"]],
                labels_to_remove=["INBOX"],
                confidence=confidence,
                reason=f"High-confidence spam candidate ({confidence:.2f}); quarantined to Review-Spam without deletion.",
            )
        return PlannedAction(
            message_id=msg_id,
            thread_id=thread_id,
            applied_action="route_needs_review",
            labels_to_add=[SPECIAL_LABELS["needs_review"]],
            labels_to_remove=[],
            confidence=confidence,
            reason=f"Low-confidence spam signal ({confidence:.2f}); kept in Inbox under Needs-Review.",
        )

    # 2. Confidence gate for non-spam automated labeling
    if confidence < config.confidence_threshold:
        return PlannedAction(
            message_id=msg_id,
            thread_id=thread_id,
            applied_action="route_needs_review",
            labels_to_add=[SPECIAL_LABELS["needs_review"]],
            labels_to_remove=[],
            confidence=confidence,
            reason=f"Confidence ({confidence:.2f}) below {config.confidence_threshold:.2f} gate; routed to Needs-Review.",
        )

    category_label = LABEL_BY_EMAIL_TYPE.get(email_type, LABEL_BY_EMAIL_TYPE["Other"])
    labels_to_add = [category_label]

    # 3. Urgent items stay in Inbox and get Triage/P1-Urgent
    if priority == "P1_Urgent":
        labels_to_add.append(SPECIAL_LABELS["p1_urgent"])
        return PlannedAction(
            message_id=msg_id,
            thread_id=thread_id,
            applied_action="label_and_keep_inbox",
            labels_to_add=labels_to_add,
            labels_to_remove=[],
            confidence=confidence,
            reason="High-confidence P1_Urgent message; labeled and retained in Inbox.",
        )

    # 4. Safe skip-inbox ONLY for high-confidence P3_Low Newsletter/Promo when enabled
    if (
        email_type == "Newsletter/Promo"
        and priority == "P3_Low"
        and config.archive_low_priority_promos
        and confidence >= config.archive_promo_confidence_threshold
    ):
        return PlannedAction(
            message_id=msg_id,
            thread_id=thread_id,
            applied_action="label_and_archive",
            labels_to_add=labels_to_add,
            labels_to_remove=["INBOX"],
            confidence=confidence,
            reason=(
                f"Low-priority promo/newsletter ({confidence:.2f} >= {config.archive_promo_confidence_threshold:.2f}); "
                "labeled and archived out of Inbox."
            ),
        )

    # 5. Default safe action: apply category label, keep Inbox intact
    return PlannedAction(
        message_id=msg_id,
        thread_id=thread_id,
        applied_action="label_and_keep_inbox",
        labels_to_add=labels_to_add,
        labels_to_remove=[],
        confidence=confidence,
        reason="High-confidence classification; labeled without removing from Inbox.",
    )


def execute_actions(
    *,
    store: StateStore,
    gmail: GmailClientProtocol | None,
    config: TriageConfig,
    mode: str,
    limit: int = 200,
) -> dict[str, Any]:
    """Execute planned actions in 'dry_run' (shadow) or 'live' mode with full idempotency."""
    if mode not in {"dry_run", "live"}:
        raise ValueError(f"Unsupported mode '{mode}'. Must be 'dry_run' or 'live'.")

    items = store.get_classifications_for_action(
        prompt_version=config.prompt_version,
        rule_version=config.rule_version,
        limit=limit,
    )

    label_name_to_id: dict[str, str] = {}
    if mode == "live":
        if gmail is None:
            raise RuntimeError("Live mode requires an authenticated Gmail client.")
        needed_labels: set[str] = set()
        for item in items:
            planned = plan_action(item, config)
            needed_labels.update(planned.labels_to_add)
        label_name_to_id = gmail.ensure_labels(sorted(needed_labels))

    results: list[dict[str, Any]] = []
    counts: dict[str, int] = {
        "total": len(items),
        "executed_live": 0,
        "simulated_dry_run": 0,
        "skipped_idempotent": 0,
    }

    for item in items:
        planned = plan_action(item, config)

        if mode == "dry_run":
            action_id = store.record_action(
                message_id=planned.message_id,
                thread_id=planned.thread_id,
                mode="dry_run",
                prompt_version=item["prompt_version"],
                rule_version=item["rule_version"],
                model_version=item["model_version"],
                confidence=planned.confidence,
                applied_action=planned.applied_action,
                labels_added=planned.labels_to_add,
                labels_removed=planned.labels_to_remove,
                executed=False,
            )
            counts["simulated_dry_run"] += 1
            results.append(
                {
                    "action_id": action_id,
                    "message_id": planned.message_id,
                    "subject": item["subject"],
                    "applied_action": planned.applied_action,
                    "labels_added": planned.labels_to_add,
                    "labels_removed": planned.labels_to_remove,
                    "confidence": planned.confidence,
                    "executed": False,
                    "reason": planned.reason,
                }
            )
            continue

        # Live mode idempotency guard
        already_done = store.has_executed_live_action(
            message_id=planned.message_id,
            prompt_version=item["prompt_version"],
            rule_version=item["rule_version"],
            applied_action=planned.applied_action,
        )
        if already_done:
            store.record_action(
                message_id=planned.message_id,
                thread_id=planned.thread_id,
                mode="live",
                prompt_version=item["prompt_version"],
                rule_version=item["rule_version"],
                model_version=item["model_version"],
                confidence=planned.confidence,
                applied_action="noop_already_applied",
                labels_added=[],
                labels_removed=[],
                executed=False,
            )
            counts["skipped_idempotent"] += 1
            results.append(
                {
                    "message_id": planned.message_id,
                    "subject": item["subject"],
                    "applied_action": "noop_already_applied",
                    "labels_added": [],
                    "labels_removed": [],
                    "confidence": planned.confidence,
                    "executed": False,
                    "reason": "Already applied for this prompt/rule version.",
                }
            )
            continue

        add_ids = [label_name_to_id.get(name, name) for name in planned.labels_to_add]
        remove_ids = [
            label_name_to_id.get(name, name) for name in planned.labels_to_remove
        ]
        updated_labels = gmail.modify_message(  # type: ignore[union-attr]
            planned.message_id,
            add_label_ids=add_ids,
            remove_label_ids=remove_ids,
        )
        # Store human-readable label names alongside Gmail system IDs
        id_to_name = {v: k for k, v in label_name_to_id.items()}
        readable_labels = [id_to_name.get(lid, lid) for lid in updated_labels]
        store.update_message_labels(planned.message_id, readable_labels)

        action_id = store.record_action(
            message_id=planned.message_id,
            thread_id=planned.thread_id,
            mode="live",
            prompt_version=item["prompt_version"],
            rule_version=item["rule_version"],
            model_version=item["model_version"],
            confidence=planned.confidence,
            applied_action=planned.applied_action,
            labels_added=planned.labels_to_add,
            labels_removed=planned.labels_to_remove,
            executed=True,
        )
        counts["executed_live"] += 1
        results.append(
            {
                "action_id": action_id,
                "message_id": planned.message_id,
                "subject": item["subject"],
                "applied_action": planned.applied_action,
                "labels_added": planned.labels_to_add,
                "labels_removed": planned.labels_to_remove,
                "confidence": planned.confidence,
                "executed": True,
                "reason": planned.reason,
            }
        )

    return {"mode": mode, "counts": counts, "actions": results}
