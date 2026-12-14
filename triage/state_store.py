"""DuckDB persistent state store for sync cursors, cleaned messages, classifications, actions, and feedback."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class StateStore:
    """Idempotent DuckDB state manager for the Gmail triage pipeline."""

    db_path: Path

    def __post_init__(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(str(self.db_path))
        self.init_schema()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "StateStore":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def init_schema(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sync_state (
                account_id VARCHAR PRIMARY KEY,
                history_id VARCHAR,
                last_sync_at TIMESTAMPTZ NOT NULL,
                sync_mode VARCHAR NOT NULL,
                messages_synced INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                message_id VARCHAR PRIMARY KEY,
                thread_id VARCHAR NOT NULL,
                account_id VARCHAR NOT NULL,
                internal_date_ms BIGINT NOT NULL,
                received_at TIMESTAMPTZ NOT NULL,
                sender VARCHAR NOT NULL,
                sender_email VARCHAR NOT NULL,
                sender_domain VARCHAR NOT NULL,
                subject VARCHAR NOT NULL,
                snippet VARCHAR NOT NULL,
                cleaned_body VARCHAR NOT NULL,
                raw_headers_json VARCHAR NOT NULL,
                gmail_label_ids_json VARCHAR NOT NULL,
                pii_redactions_count INTEGER NOT NULL DEFAULT 0,
                pii_types_json VARCHAR NOT NULL DEFAULT '[]',
                ingested_at TIMESTAMPTZ NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL
            );
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS classifications (
                run_key VARCHAR PRIMARY KEY,
                message_id VARCHAR NOT NULL,
                thread_id VARCHAR NOT NULL,
                source VARCHAR NOT NULL,
                rule_name VARCHAR,
                email_type VARCHAR NOT NULL,
                priority VARCHAR NOT NULL,
                is_spam_candidate BOOLEAN NOT NULL,
                confidence DOUBLE NOT NULL,
                rationale VARCHAR NOT NULL,
                prompt_version VARCHAR NOT NULL,
                rule_version VARCHAR NOT NULL,
                model_version VARCHAR NOT NULL,
                created_at TIMESTAMPTZ NOT NULL
            );
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS action_logs (
                action_id VARCHAR PRIMARY KEY,
                message_id VARCHAR NOT NULL,
                thread_id VARCHAR NOT NULL,
                mode VARCHAR NOT NULL,
                prompt_version VARCHAR NOT NULL,
                rule_version VARCHAR NOT NULL,
                model_version VARCHAR NOT NULL,
                confidence DOUBLE NOT NULL,
                applied_action VARCHAR NOT NULL,
                labels_added_json VARCHAR NOT NULL,
                labels_removed_json VARCHAR NOT NULL,
                executed BOOLEAN NOT NULL,
                created_at TIMESTAMPTZ NOT NULL
            );
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS feedback (
                feedback_id VARCHAR PRIMARY KEY,
                message_id VARCHAR NOT NULL,
                thread_id VARCHAR NOT NULL,
                predicted_email_type VARCHAR NOT NULL,
                predicted_priority VARCHAR NOT NULL,
                predicted_spam BOOLEAN NOT NULL,
                predicted_labels_json VARCHAR NOT NULL,
                observed_gmail_labels_json VARCHAR NOT NULL,
                inferred_override_type VARCHAR NOT NULL,
                override_detected BOOLEAN NOT NULL,
                notes VARCHAR NOT NULL,
                evaluated_at TIMESTAMPTZ NOT NULL
            );
            """
        )

    def get_sync_cursor(self, account_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT account_id, history_id, last_sync_at, sync_mode, messages_synced
            FROM sync_state
            WHERE account_id = ?
            """,
            [account_id],
        ).fetchone()
        if not row:
            return None
        return {
            "account_id": row[0],
            "history_id": row[1],
            "last_sync_at": row[2].isoformat() if row[2] else None,
            "sync_mode": row[3],
            "messages_synced": row[4],
        }

    def upsert_sync_cursor(
        self,
        account_id: str,
        history_id: str | None,
        sync_mode: str,
        messages_synced: int,
    ) -> None:
        now = utc_now()
        self.conn.execute(
            """
            INSERT INTO sync_state (account_id, history_id, last_sync_at, sync_mode, messages_synced)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (account_id) DO UPDATE SET
                history_id = COALESCE(EXCLUDED.history_id, sync_state.history_id),
                last_sync_at = EXCLUDED.last_sync_at,
                sync_mode = EXCLUDED.sync_mode,
                messages_synced = EXCLUDED.messages_synced
            """,
            [account_id, history_id, now, sync_mode, messages_synced],
        )

    def upsert_message(
        self,
        *,
        message_id: str,
        thread_id: str,
        account_id: str,
        internal_date_ms: int,
        sender: str,
        sender_email: str,
        sender_domain: str,
        subject: str,
        snippet: str,
        cleaned_body: str,
        raw_headers: dict[str, str],
        gmail_label_ids: list[str],
        pii_redactions_count: int,
        pii_types: list[str],
    ) -> None:
        now = utc_now()
        received_at = datetime.fromtimestamp(
            internal_date_ms / 1000.0, tz=timezone.utc
        )
        self.conn.execute(
            """
            INSERT INTO messages (
                message_id, thread_id, account_id, internal_date_ms, received_at,
                sender, sender_email, sender_domain, subject, snippet, cleaned_body,
                raw_headers_json, gmail_label_ids_json, pii_redactions_count,
                pii_types_json, ingested_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (message_id) DO UPDATE SET
                thread_id = EXCLUDED.thread_id,
                sender = EXCLUDED.sender,
                sender_email = EXCLUDED.sender_email,
                sender_domain = EXCLUDED.sender_domain,
                subject = EXCLUDED.subject,
                snippet = EXCLUDED.snippet,
                cleaned_body = EXCLUDED.cleaned_body,
                raw_headers_json = EXCLUDED.raw_headers_json,
                gmail_label_ids_json = EXCLUDED.gmail_label_ids_json,
                pii_redactions_count = EXCLUDED.pii_redactions_count,
                pii_types_json = EXCLUDED.pii_types_json,
                updated_at = EXCLUDED.updated_at
            """,
            [
                message_id,
                thread_id,
                account_id,
                internal_date_ms,
                received_at,
                sender,
                sender_email,
                sender_domain,
                subject,
                snippet,
                cleaned_body,
                json.dumps(raw_headers),
                json.dumps(gmail_label_ids),
                pii_redactions_count,
                json.dumps(pii_types),
                now,
                now,
            ],
        )

    def update_message_labels(self, message_id: str, gmail_label_ids: list[str]) -> None:
        self.conn.execute(
            """
            UPDATE messages
            SET gmail_label_ids_json = ?, updated_at = ?
            WHERE message_id = ?
            """,
            [json.dumps(gmail_label_ids), utc_now(), message_id],
        )

    def get_unclassified_messages(
        self,
        *,
        prompt_version: str,
        rule_version: str,
        limit: int = 200,
        force: bool = False,
    ) -> list[dict[str, Any]]:
        if force:
            rows = self.conn.execute(
                """
                SELECT message_id, thread_id, account_id, internal_date_ms, sender,
                       sender_email, sender_domain, subject, snippet, cleaned_body,
                       raw_headers_json, gmail_label_ids_json, pii_redactions_count, pii_types_json
                FROM messages
                ORDER BY internal_date_ms DESC
                LIMIT ?
                """,
                [limit],
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT m.message_id, m.thread_id, m.account_id, m.internal_date_ms, m.sender,
                       m.sender_email, m.sender_domain, m.subject, m.snippet, m.cleaned_body,
                       m.raw_headers_json, m.gmail_label_ids_json, m.pii_redactions_count, m.pii_types_json
                FROM messages m
                LEFT JOIN classifications c
                  ON c.message_id = m.message_id
                 AND c.prompt_version = ?
                 AND c.rule_version = ?
                WHERE c.run_key IS NULL
                ORDER BY m.internal_date_ms DESC
                LIMIT ?
                """,
                [prompt_version, rule_version, limit],
            ).fetchall()
        return [self._row_to_message_dict(r) for r in rows]

    @staticmethod
    def _row_to_message_dict(row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "message_id": row[0],
            "thread_id": row[1],
            "account_id": row[2],
            "internal_date_ms": row[3],
            "sender": row[4],
            "sender_email": row[5],
            "sender_domain": row[6],
            "subject": row[7],
            "snippet": row[8],
            "cleaned_body": row[9],
            "raw_headers": json.loads(row[10]),
            "gmail_label_ids": json.loads(row[11]),
            "pii_redactions_count": row[12],
            "pii_types": json.loads(row[13]),
        }

    def upsert_classification(
        self,
        *,
        message_id: str,
        thread_id: str,
        source: str,
        rule_name: str | None,
        email_type: str,
        priority: str,
        is_spam_candidate: bool,
        confidence: float,
        rationale: str,
        prompt_version: str,
        rule_version: str,
        model_version: str,
    ) -> str:
        run_key = f"{message_id}:{prompt_version}:{rule_version}"
        now = utc_now()
        self.conn.execute(
            """
            INSERT INTO classifications (
                run_key, message_id, thread_id, source, rule_name, email_type,
                priority, is_spam_candidate, confidence, rationale,
                prompt_version, rule_version, model_version, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (run_key) DO UPDATE SET
                source = EXCLUDED.source,
                rule_name = EXCLUDED.rule_name,
                email_type = EXCLUDED.email_type,
                priority = EXCLUDED.priority,
                is_spam_candidate = EXCLUDED.is_spam_candidate,
                confidence = EXCLUDED.confidence,
                rationale = EXCLUDED.rationale,
                model_version = EXCLUDED.model_version,
                created_at = EXCLUDED.created_at
            """,
            [
                run_key,
                message_id,
                thread_id,
                source,
                rule_name,
                email_type,
                priority,
                is_spam_candidate,
                float(confidence),
                rationale,
                prompt_version,
                rule_version,
                model_version,
                now,
            ],
        )
        return run_key

    def get_classifications_for_action(
        self,
        *,
        prompt_version: str,
        rule_version: str,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT c.message_id, c.thread_id, c.source, c.rule_name, c.email_type,
                   c.priority, c.is_spam_candidate, c.confidence, c.rationale,
                   c.prompt_version, c.rule_version, c.model_version,
                   m.sender, m.subject, m.gmail_label_ids_json, m.internal_date_ms
            FROM classifications c
            JOIN messages m ON m.message_id = c.message_id
            WHERE c.prompt_version = ? AND c.rule_version = ?
            ORDER BY m.internal_date_ms DESC
            LIMIT ?
            """,
            [prompt_version, rule_version, limit],
        ).fetchall()
        return [
            {
                "message_id": r[0],
                "thread_id": r[1],
                "source": r[2],
                "rule_name": r[3],
                "email_type": r[4],
                "priority": r[5],
                "is_spam_candidate": bool(r[6]),
                "confidence": float(r[7]),
                "rationale": r[8],
                "prompt_version": r[9],
                "rule_version": r[10],
                "model_version": r[11],
                "sender": r[12],
                "subject": r[13],
                "gmail_label_ids": json.loads(r[14]),
                "internal_date_ms": r[15],
            }
            for r in rows
        ]

    def has_executed_live_action(
        self,
        *,
        message_id: str,
        prompt_version: str,
        rule_version: str,
        applied_action: str,
    ) -> bool:
        row = self.conn.execute(
            """
            SELECT 1 FROM action_logs
            WHERE message_id = ?
              AND prompt_version = ?
              AND rule_version = ?
              AND mode = 'live'
              AND applied_action = ?
              AND executed = TRUE
            LIMIT 1
            """,
            [message_id, prompt_version, rule_version, applied_action],
        ).fetchone()
        return row is not None

    def record_action(
        self,
        *,
        message_id: str,
        thread_id: str,
        mode: str,
        prompt_version: str,
        rule_version: str,
        model_version: str,
        confidence: float,
        applied_action: str,
        labels_added: list[str],
        labels_removed: list[str],
        executed: bool,
    ) -> str:
        raw_id = f"{message_id}:{mode}:{prompt_version}:{rule_version}:{applied_action}:{utc_now().isoformat()}"
        if mode == "dry_run":
            # Idempotent dry-run log key per version & message
            raw_id = f"{message_id}:{mode}:{prompt_version}:{rule_version}"
        elif applied_action != "noop_already_applied":
            raw_id = f"{message_id}:{mode}:{prompt_version}:{rule_version}:{applied_action}"

        action_id = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:24]
        self.conn.execute(
            """
            INSERT INTO action_logs (
                action_id, message_id, thread_id, mode, prompt_version, rule_version,
                model_version, confidence, applied_action, labels_added_json,
                labels_removed_json, executed, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (action_id) DO UPDATE SET
                confidence = EXCLUDED.confidence,
                applied_action = EXCLUDED.applied_action,
                labels_added_json = EXCLUDED.labels_added_json,
                labels_removed_json = EXCLUDED.labels_removed_json,
                executed = EXCLUDED.executed,
                created_at = EXCLUDED.created_at
            """,
            [
                action_id,
                message_id,
                thread_id,
                mode,
                prompt_version,
                rule_version,
                model_version,
                float(confidence),
                applied_action,
                json.dumps(labels_added),
                json.dumps(labels_removed),
                executed,
                utc_now(),
            ],
        )
        return action_id

    def upsert_feedback(
        self,
        *,
        message_id: str,
        thread_id: str,
        predicted_email_type: str,
        predicted_priority: str,
        predicted_spam: bool,
        predicted_labels: list[str],
        observed_gmail_labels: list[str],
        inferred_override_type: str,
        override_detected: bool,
        notes: str,
    ) -> str:
        feedback_id = hashlib.sha256(
            f"{message_id}:latest_eval".encode("utf-8")
        ).hexdigest()[:24]
        self.conn.execute(
            """
            INSERT INTO feedback (
                feedback_id, message_id, thread_id, predicted_email_type,
                predicted_priority, predicted_spam, predicted_labels_json,
                observed_gmail_labels_json, inferred_override_type,
                override_detected, notes, evaluated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (feedback_id) DO UPDATE SET
                predicted_email_type = EXCLUDED.predicted_email_type,
                predicted_priority = EXCLUDED.predicted_priority,
                predicted_spam = EXCLUDED.predicted_spam,
                predicted_labels_json = EXCLUDED.predicted_labels_json,
                observed_gmail_labels_json = EXCLUDED.observed_gmail_labels_json,
                inferred_override_type = EXCLUDED.inferred_override_type,
                override_detected = EXCLUDED.override_detected,
                notes = EXCLUDED.notes,
                evaluated_at = EXCLUDED.evaluated_at
            """,
            [
                feedback_id,
                message_id,
                thread_id,
                predicted_email_type,
                predicted_priority,
                predicted_spam,
                json.dumps(predicted_labels),
                json.dumps(observed_gmail_labels),
                inferred_override_type,
                override_detected,
                notes,
                utc_now(),
            ],
        )
        return feedback_id

    def get_dashboard_snapshot(self, account_id: str | None = None) -> dict[str, Any]:
        where_clause = "WHERE m.account_id = ?" if account_id else ""
        params: list[Any] = [account_id] if account_id else []

        msg_rows = self.conn.execute(
            f"""
            WITH latest_cls AS (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY message_id ORDER BY created_at DESC) AS rn
                FROM classifications
            ),
            latest_act AS (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY message_id ORDER BY created_at DESC) AS rn
                FROM action_logs
            ),
            latest_fb AS (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY message_id ORDER BY evaluated_at DESC) AS rn
                FROM feedback
            )
            SELECT
                m.message_id, m.thread_id, m.account_id, m.received_at,
                m.sender, m.sender_email, m.sender_domain, m.subject, m.snippet,
                m.cleaned_body, m.raw_headers_json, m.gmail_label_ids_json,
                m.pii_redactions_count, m.pii_types_json,
                c.source, c.rule_name, c.email_type, c.priority,
                c.is_spam_candidate, c.confidence, c.rationale,
                c.prompt_version, c.rule_version, c.model_version,
                a.mode, a.applied_action, a.labels_added_json, a.labels_removed_json, a.executed,
                f.inferred_override_type, f.override_detected, f.notes
            FROM messages m
            LEFT JOIN latest_cls c ON c.message_id = m.message_id AND c.rn = 1
            LEFT JOIN latest_act a ON a.message_id = m.message_id AND a.rn = 1
            LEFT JOIN latest_fb f ON f.message_id = m.message_id AND f.rn = 1
            {where_clause}
            ORDER BY m.internal_date_ms DESC
            """,
            params,
        ).fetchall()

        messages = []
        for r in msg_rows:
            messages.append(
                {
                    "message_id": r[0],
                    "thread_id": r[1],
                    "account_id": r[2],
                    "received_at": r[3].isoformat() if r[3] else None,
                    "sender": r[4],
                    "sender_email": r[5],
                    "sender_domain": r[6],
                    "subject": r[7],
                    "snippet": r[8],
                    "cleaned_body": r[9],
                    "raw_headers": json.loads(r[10]),
                    "gmail_label_ids": json.loads(r[11]),
                    "pii_redactions_count": r[12],
                    "pii_types": json.loads(r[13]),
                    "classification": (
                        {
                            "source": r[14],
                            "rule_name": r[15],
                            "email_type": r[16],
                            "priority": r[17],
                            "is_spam_candidate": bool(r[18]),
                            "confidence": float(r[19]),
                            "rationale": r[20],
                            "prompt_version": r[21],
                            "rule_version": r[22],
                            "model_version": r[23],
                        }
                        if r[16] is not None
                        else None
                    ),
                    "latest_action": (
                        {
                            "mode": r[24],
                            "applied_action": r[25],
                            "labels_added": json.loads(r[26]),
                            "labels_removed": json.loads(r[27]),
                            "executed": bool(r[28]),
                        }
                        if r[25] is not None
                        else None
                    ),
                    "feedback": (
                        {
                            "inferred_override_type": r[29],
                            "override_detected": bool(r[30]),
                            "notes": r[31],
                        }
                        if r[29] is not None
                        else None
                    ),
                }
            )

        action_rows = self.conn.execute(
            """
            SELECT action_id, message_id, thread_id, mode, prompt_version,
                   rule_version, model_version, confidence, applied_action,
                   labels_added_json, labels_removed_json, executed, created_at
            FROM action_logs
            ORDER BY created_at DESC
            LIMIT 200
            """
        ).fetchall()
        action_logs = [
            {
                "action_id": r[0],
                "message_id": r[1],
                "thread_id": r[2],
                "mode": r[3],
                "prompt_version": r[4],
                "rule_version": r[5],
                "model_version": r[6],
                "confidence": float(r[7]),
                "applied_action": r[8],
                "labels_added": json.loads(r[9]),
                "labels_removed": json.loads(r[10]),
                "executed": bool(r[11]),
                "created_at": r[12].isoformat() if r[12] else None,
            }
            for r in action_rows
        ]

        sync_rows = self.conn.execute(
            """
            SELECT account_id, history_id, last_sync_at, sync_mode, messages_synced
            FROM sync_state
            ORDER BY last_sync_at DESC
            """
        ).fetchall()
        sync_states = [
            {
                "account_id": r[0],
                "history_id": r[1],
                "last_sync_at": r[2].isoformat() if r[2] else None,
                "sync_mode": r[3],
                "messages_synced": r[4],
            }
            for r in sync_rows
        ]

        feedback_rows = self.conn.execute(
            """
            SELECT feedback_id, message_id, thread_id, predicted_email_type,
                   predicted_priority, predicted_spam, predicted_labels_json,
                   observed_gmail_labels_json, inferred_override_type,
                   override_detected, notes, evaluated_at
            FROM feedback
            ORDER BY evaluated_at DESC
            LIMIT 200
            """
        ).fetchall()
        feedback_logs = [
            {
                "feedback_id": r[0],
                "message_id": r[1],
                "thread_id": r[2],
                "predicted_email_type": r[3],
                "predicted_priority": r[4],
                "predicted_spam": bool(r[5]),
                "predicted_labels": json.loads(r[6]),
                "observed_gmail_labels": json.loads(r[7]),
                "inferred_override_type": r[8],
                "override_detected": bool(r[9]),
                "notes": r[10],
                "evaluated_at": r[11].isoformat() if r[11] else None,
            }
            for r in feedback_rows
        ]

        return {
            "messages": messages,
            "action_logs": action_logs,
            "sync_states": sync_states,
            "feedback_logs": feedback_logs,
        }
