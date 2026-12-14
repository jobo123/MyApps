"""Command-line interface for staged Gmail triage: ingest, classify, act, evaluate, override, and status."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from triage.actions import execute_actions
from triage.classifier import GeminiClassifier
from triage.cleaner import clean_gmail_message
from triage.config import TriageConfig
from triage.evaluator import evaluate_feedback_loop
from triage.gmail_client import LiveGmailClient, SandboxGmailClient
from triage.rules import evaluate_deterministic_rules
from triage.state_store import StateStore


def _get_gmail_client(source: str, token: str | None) -> LiveGmailClient | SandboxGmailClient:
    if source == "sandbox":
        return SandboxGmailClient()
    resolved_token = token or os.environ.get("GMAIL_ACCESS_TOKEN", "").strip()
    if not resolved_token:
        raise RuntimeError(
            "GMAIL_ACCESS_TOKEN is required when --source live is selected."
        )
    return LiveGmailClient(resolved_token)


def cmd_ingest(args: argparse.Namespace, config: TriageConfig) -> dict[str, Any]:
    gmail = _get_gmail_client(args.source, args.token)
    try:
        profile = gmail.get_profile()
        account_id = str(profile.get("emailAddress") or args.source)
        with StateStore(config.db_path) as store:
            cursor = store.get_sync_cursor(account_id)
            start_history = None if args.full else (cursor or {}).get("history_id")
            sync_result = gmail.sync_message_ids(
                start_history_id=start_history,
                query=args.query or config.inbox_query,
                max_results=args.max_messages or config.max_ingest_batch,
            )
            msg_ids: list[str] = sync_result["message_ids"]
            ingested = 0
            pii_redacted_msgs = 0

            for msg_id in msg_ids:
                raw_msg = gmail.get_message(msg_id)
                cleaned = clean_gmail_message(
                    raw_msg,
                    max_body_chars=config.max_body_chars,
                    max_subject_chars=config.max_subject_chars,
                )
                store.upsert_message(
                    message_id=cleaned.message_id,
                    thread_id=cleaned.thread_id,
                    account_id=account_id,
                    internal_date_ms=cleaned.internal_date_ms,
                    sender=cleaned.sender,
                    sender_email=cleaned.sender_email,
                    sender_domain=cleaned.sender_domain,
                    subject=cleaned.subject,
                    snippet=cleaned.snippet,
                    cleaned_body=cleaned.cleaned_body,
                    raw_headers=cleaned.headers,
                    gmail_label_ids=cleaned.gmail_label_ids,
                    pii_redactions_count=cleaned.pii_redactions_count,
                    pii_types=cleaned.pii_types,
                )
                ingested += 1
                if cleaned.pii_redactions_count > 0:
                    pii_redacted_msgs += 1

            store.upsert_sync_cursor(
                account_id=account_id,
                history_id=sync_result.get("history_id"),
                sync_mode=sync_result["sync_mode"],
                messages_synced=ingested,
            )
            return {
                "command": "ingest",
                "source": args.source,
                "account_id": account_id,
                "sync_mode": sync_result["sync_mode"],
                "history_id": sync_result.get("history_id"),
                "messages_ingested": ingested,
                "messages_with_pii_scrubbed": pii_redacted_msgs,
            }
    finally:
        if isinstance(gmail, LiveGmailClient):
            gmail.close()


def cmd_classify(args: argparse.Namespace, config: TriageConfig) -> dict[str, Any]:
    with StateStore(config.db_path) as store:
        pending = store.get_unclassified_messages(
            prompt_version=config.prompt_version,
            rule_version=config.rule_version,
            limit=args.limit,
            force=args.force,
        )
        llm_classifier: GeminiClassifier | None = None
        rule_hits = 0
        llm_hits = 0
        classified_items: list[dict[str, Any]] = []

        for msg in pending:
            rule_decision = evaluate_deterministic_rules(msg, config)
            if rule_decision is not None:
                store.upsert_classification(
                    message_id=msg["message_id"],
                    thread_id=msg["thread_id"],
                    source="rule",
                    rule_name=rule_decision.rule_name,
                    email_type=rule_decision.email_type,
                    priority=rule_decision.priority,
                    is_spam_candidate=rule_decision.is_spam_candidate,
                    confidence=rule_decision.confidence,
                    rationale=rule_decision.rationale,
                    prompt_version=config.prompt_version,
                    rule_version=config.rule_version,
                    model_version="deterministic_rules",
                )
                rule_hits += 1
                classified_items.append(
                    {
                        "message_id": msg["message_id"],
                        "source": "rule",
                        "rule_name": rule_decision.rule_name,
                        "email_type": rule_decision.email_type,
                        "priority": rule_decision.priority,
                        "is_spam_candidate": rule_decision.is_spam_candidate,
                        "confidence": rule_decision.confidence,
                    }
                )
                continue

            if llm_classifier is None:
                llm_classifier = GeminiClassifier(config)

            llm_out = llm_classifier.classify(msg)
            store.upsert_classification(
                message_id=msg["message_id"],
                thread_id=msg["thread_id"],
                source="llm",
                rule_name=None,
                email_type=llm_out.email_type,
                priority=llm_out.priority,
                is_spam_candidate=llm_out.is_spam_candidate,
                confidence=llm_out.confidence,
                rationale=llm_out.rationale,
                prompt_version=config.prompt_version,
                rule_version=config.rule_version,
                model_version=config.model_version,
            )
            llm_hits += 1
            classified_items.append(
                {
                    "message_id": msg["message_id"],
                    "source": "llm",
                    "email_type": llm_out.email_type,
                    "priority": llm_out.priority,
                    "is_spam_candidate": llm_out.is_spam_candidate,
                    "confidence": llm_out.confidence,
                }
            )

        return {
            "command": "classify",
            "processed": len(pending),
            "rule_classified": rule_hits,
            "llm_classified": llm_hits,
            "prompt_version": config.prompt_version,
            "rule_version": config.rule_version,
            "model_version": config.model_version,
            "items": classified_items,
        }


def cmd_act(args: argparse.Namespace, config: TriageConfig) -> dict[str, Any]:
    mode = "live" if args.live else "dry_run"
    gmail = (
        _get_gmail_client(args.source, args.token) if mode == "live" else None
    )
    try:
        with StateStore(config.db_path) as store:
            result = execute_actions(
                store=store,
                gmail=gmail,
                config=config,
                mode=mode,
                limit=args.limit,
            )
            return {"command": "act", **result}
    finally:
        if isinstance(gmail, LiveGmailClient):
            gmail.close()


def cmd_evaluate(args: argparse.Namespace, config: TriageConfig) -> dict[str, Any]:
    refresh = args.source == "live"
    gmail = _get_gmail_client(args.source, args.token) if refresh else None
    try:
        with StateStore(config.db_path) as store:
            report = evaluate_feedback_loop(
                store=store,
                gmail=gmail,
                config=config,
                refresh_from_gmail=refresh,
            )
            return {"command": "evaluate", **report}
    finally:
        if isinstance(gmail, LiveGmailClient):
            gmail.close()


def cmd_override(args: argparse.Namespace, config: TriageConfig) -> dict[str, Any]:
    """Record a human label override (and optionally apply to live Gmail) for feedback calibration."""
    labels = [lbl.strip() for lbl in args.labels.split(",") if lbl.strip()]
    gmail = _get_gmail_client(args.source, args.token) if args.source == "live" else None
    try:
        with StateStore(config.db_path) as store:
            if gmail is not None and isinstance(gmail, LiveGmailClient):
                label_map = gmail.ensure_labels(
                    [l for l in labels if l.startswith("Triage/")]
                )
                snapshot = store.get_dashboard_snapshot()
                msg_row = next(
                    (m for m in snapshot["messages"] if m["message_id"] == args.message_id),
                    None,
                )
                current_names = set((msg_row or {}).get("gmail_label_ids") or [])
                target_names = set(labels)
                to_add = [label_map.get(l, l) for l in target_names - current_names]
                to_remove = [
                    label_map.get(l, l)
                    for l in current_names - target_names
                    if l.startswith("Triage/") or l in {"INBOX", "STARRED"}
                ]
                if to_add or to_remove:
                    gmail.modify_message(
                        args.message_id,
                        add_label_ids=to_add,
                        remove_label_ids=to_remove,
                    )

            store.update_message_labels(args.message_id, labels)
            report = evaluate_feedback_loop(
                store=store,
                gmail=None,
                config=config,
                refresh_from_gmail=False,
            )
            return {
                "command": "override",
                "message_id": args.message_id,
                "labels": labels,
                "feedback_summary": report["feedback_summary"],
            }
    finally:
        if isinstance(gmail, LiveGmailClient):
            gmail.close()


def cmd_status(args: argparse.Namespace, config: TriageConfig) -> dict[str, Any]:
    with StateStore(config.db_path) as store:
        snapshot = store.get_dashboard_snapshot(account_id=args.account_id)
        return {
            "command": "status",
            "config": {
                "prompt_version": config.prompt_version,
                "rule_version": config.rule_version,
                "model_version": config.model_version,
                "confidence_threshold": config.confidence_threshold,
                "spam_confidence_threshold": config.spam_confidence_threshold,
                "archive_low_priority_promos": config.archive_low_priority_promos,
                "inbox_query": config.inbox_query,
            },
            **snapshot,
        }


def cmd_reset(args: argparse.Namespace, config: TriageConfig) -> dict[str, Any]:
    account_id = args.account_id
    with StateStore(config.db_path) as store:
        msg_ids = [
            r[0]
            for r in store.conn.execute(
                "SELECT message_id FROM messages WHERE account_id = ?", [account_id]
            ).fetchall()
        ]
        for mid in msg_ids:
            store.conn.execute("DELETE FROM classifications WHERE message_id = ?", [mid])
            store.conn.execute("DELETE FROM action_logs WHERE message_id = ?", [mid])
            store.conn.execute("DELETE FROM feedback WHERE message_id = ?", [mid])
        store.conn.execute("DELETE FROM messages WHERE account_id = ?", [account_id])
        store.conn.execute("DELETE FROM sync_state WHERE account_id = ?", [account_id])
        return {"command": "reset", "account_id": account_id, "deleted_messages": len(msg_ids)}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="triage",
        description="Modular Gmail triage and cleanup pipeline backed by DuckDB.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", help="Sync and PII-scrub Gmail messages.")
    p_ingest.add_argument("--source", choices=["live", "sandbox"], default="sandbox")
    p_ingest.add_argument("--token", default=None)
    p_ingest.add_argument("--query", default=None)
    p_ingest.add_argument("--max-messages", type=int, default=150)
    p_ingest.add_argument("--full", action="store_true")

    p_cls = sub.add_parser("classify", help="Run deterministic rules then structured Gemini classifier.")
    p_cls.add_argument("--limit", type=int, default=200)
    p_cls.add_argument("--force", action="store_true")

    p_act = sub.add_parser("act", help="Plan or execute safe Gmail triage actions.")
    mode_group = p_act.add_mutually_exclusive_group()
    mode_group.add_argument("--dry-run", action="store_true", default=False)
    mode_group.add_argument("--live", action="store_true", default=False)
    p_act.add_argument("--source", choices=["live", "sandbox"], default="sandbox")
    p_act.add_argument("--token", default=None)
    p_act.add_argument("--limit", type=int, default=200)

    p_eval = sub.add_parser("evaluate", help="Run shadow audit and override feedback loop.")
    p_eval.add_argument("--source", choices=["live", "sandbox"], default="sandbox")
    p_eval.add_argument("--token", default=None)

    p_ovr = sub.add_parser("override", help="Record a manual label override for feedback evaluation.")
    p_ovr.add_argument("--message-id", required=True)
    p_ovr.add_argument("--labels", required=True, help="Comma-separated observed labels")
    p_ovr.add_argument("--source", choices=["live", "sandbox"], default="sandbox")
    p_ovr.add_argument("--token", default=None)

    p_status = sub.add_parser("status", help="Inspect current DuckDB triage state.")
    p_status.add_argument("--account-id", default=None)

    p_reset = sub.add_parser("reset", help="Reset persisted DuckDB state for an account.")
    p_reset.add_argument("--account-id", required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = TriageConfig()
    config.ensure_dirs()

    handlers = {
        "ingest": cmd_ingest,
        "classify": cmd_classify,
        "act": cmd_act,
        "evaluate": cmd_evaluate,
        "override": cmd_override,
        "status": cmd_status,
        "reset": cmd_reset,
    }
    try:
        output = handlers[args.command](args, config)
        print(json.dumps(output, indent=2))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
