"""Gmail REST API client with incremental historyId sync, 404 fallback, and realistic Sandbox replay."""

from __future__ import annotations

import base64
import time
from typing import Any, Protocol

import httpx


GMAIL_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"


class GmailClientProtocol(Protocol):
    def get_profile(self) -> dict[str, Any]: ...

    def sync_message_ids(
        self,
        *,
        start_history_id: str | None,
        query: str,
        max_results: int,
    ) -> dict[str, Any]: ...

    def get_message(self, message_id: str) -> dict[str, Any]: ...

    def list_labels(self) -> dict[str, str]: ...

    def ensure_labels(self, label_names: list[str]) -> dict[str, str]: ...

    def modify_message(
        self,
        message_id: str,
        *,
        add_label_ids: list[str],
        remove_label_ids: list[str],
    ) -> list[str]: ...


class LiveGmailClient:
    """HTTPX-based Gmail v1 REST client using OAuth Bearer access token."""

    def __init__(self, access_token: str, timeout: float = 20.0) -> None:
        if not access_token:
            raise ValueError("Gmail access token is required for LiveGmailClient.")
        self._client = httpx.Client(
            base_url=GMAIL_BASE,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=timeout,
        )

    def close(self) -> None:
        self._client.close()

    def get_profile(self) -> dict[str, Any]:
        resp = self._client.get("/profile")
        resp.raise_for_status()
        return resp.json()

    def sync_message_ids(
        self,
        *,
        start_history_id: str | None,
        query: str,
        max_results: int,
    ) -> dict[str, Any]:
        """
        Incremental sync via users.history.list when start_history_id exists.
        Falls back to messages.list on initial sync or HTTP 404 (expired historyId).
        """
        if start_history_id:
            try:
                ids: list[str] = []
                page_token: str | None = None
                latest_history = start_history_id
                while True:
                    params: dict[str, Any] = {
                        "startHistoryId": start_history_id,
                        "historyTypes": ["messageAdded", "labelAdded", "labelRemoved"],
                        "maxResults": min(max_results, 100),
                    }
                    if page_token:
                        params["pageToken"] = page_token
                    resp = self._client.get("/history", params=params)
                    if resp.status_code == 404:
                        raise FileNotFoundError("historyId expired (404)")
                    resp.raise_for_status()
                    data = resp.json()
                    latest_history = str(data.get("historyId") or latest_history)
                    for record in data.get("history") or []:
                        for added in record.get("messagesAdded") or []:
                            msg_id = (added.get("message") or {}).get("id")
                            if msg_id and msg_id not in ids:
                                ids.append(msg_id)
                        for lbl in record.get("labelsAdded") or []:
                            msg_id = (lbl.get("message") or {}).get("id")
                            if msg_id and msg_id not in ids:
                                ids.append(msg_id)
                    page_token = data.get("nextPageToken")
                    if not page_token or len(ids) >= max_results:
                        break
                return {
                    "message_ids": ids[:max_results],
                    "history_id": latest_history,
                    "sync_mode": "history",
                }
            except FileNotFoundError:
                sync_mode = "list_404_fallback"
        else:
            sync_mode = "list_full"

        profile = self.get_profile()
        latest_history = str(profile.get("historyId") or "")
        ids = []
        page_token = None
        while len(ids) < max_results:
            params = {
                "q": query,
                "maxResults": min(100, max_results - len(ids)),
            }
            if page_token:
                params["pageToken"] = page_token
            resp = self._client.get("/messages", params=params)
            resp.raise_for_status()
            data = resp.json()
            for m in data.get("messages") or []:
                if m.get("id"):
                    ids.append(m["id"])
            page_token = data.get("nextPageToken")
            if not page_token:
                break

        return {
            "message_ids": ids,
            "history_id": latest_history,
            "sync_mode": sync_mode,
        }

    def get_message(self, message_id: str) -> dict[str, Any]:
        resp = self._client.get(f"/messages/{message_id}", params={"format": "full"})
        resp.raise_for_status()
        return resp.json()

    def list_labels(self) -> dict[str, str]:
        resp = self._client.get("/labels")
        resp.raise_for_status()
        labels = resp.json().get("labels") or []
        return {str(lbl["name"]): str(lbl["id"]) for lbl in labels}

    def ensure_labels(self, label_names: list[str]) -> dict[str, str]:
        existing = self.list_labels()
        for name in label_names:
            if name in existing:
                continue
            resp = self._client.post(
                "/labels",
                json={
                    "name": name,
                    "labelListVisibility": "labelShow",
                    "messageListVisibility": "show",
                },
            )
            if resp.status_code in (200, 201):
                created = resp.json()
                existing[str(created["name"])] = str(created["id"])
            elif resp.status_code == 409:
                existing = self.list_labels()
            else:
                resp.raise_for_status()
        return existing

    def modify_message(
        self,
        message_id: str,
        *,
        add_label_ids: list[str],
        remove_label_ids: list[str],
    ) -> list[str]:
        resp = self._client.post(
            f"/messages/{message_id}/modify",
            json={
                "addLabelIds": add_label_ids,
                "removeLabelIds": remove_label_ids,
            },
        )
        resp.raise_for_status()
        return list(resp.json().get("labelIds") or [])


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def _make_raw_msg(
    *,
    msg_id: str,
    thread_id: str,
    age_minutes: int,
    sender: str,
    subject: str,
    plain_body: str = "",
    html_body: str = "",
    extra_headers: list[dict[str, str]] | None = None,
    labels: list[str] | None = None,
) -> dict[str, Any]:
    now_ms = int(time.time() * 1000) - age_minutes * 60 * 1000
    headers = [
        {"name": "From", "value": sender},
        {"name": "To", "value": "inbox-owner@acme-corp.example"},
        {"name": "Subject", "value": subject},
    ]
    if extra_headers:
        headers.extend(extra_headers)

    parts = []
    if plain_body:
        parts.append(
            {"mimeType": "text/plain", "body": {"data": _b64(plain_body)}}
        )
    if html_body:
        parts.append(
            {"mimeType": "text/html", "body": {"data": _b64(html_body)}}
        )

    payload: dict[str, Any] = {"headers": headers}
    if len(parts) == 1:
        payload["mimeType"] = parts[0]["mimeType"]
        payload["body"] = parts[0]["body"]
    else:
        payload["mimeType"] = "multipart/alternative"
        payload["parts"] = parts

    snippet = (plain_body or html_body)[:120].replace("\n", " ")
    return {
        "id": msg_id,
        "threadId": thread_id,
        "internalDate": str(now_ms),
        "labelIds": labels or ["INBOX", "UNREAD"],
        "snippet": snippet,
        "payload": payload,
    }


class SandboxGmailClient:
    """
    Deterministic historical mailbox replay client for safe dry-run auditing and tests.
    Includes tricky edge cases: OTP/PII scrubbing, quoted replies, urgent vs cold recruiter,
    real security alerts vs vendor security newsletters, and payment failures.
    """

    def __init__(self) -> None:
        self._labels: dict[str, str] = {
            "INBOX": "INBOX",
            "UNREAD": "UNREAD",
            "STARRED": "STARRED",
            "SPAM": "SPAM",
        }
        self._messages: dict[str, dict[str, Any]] = {
            m["id"]: m for m in self._build_corpus()
        }
        self._history_id = "900142"

    @staticmethod
    def _build_corpus() -> list[dict[str, Any]]:
        return [
            _make_raw_msg(
                msg_id="sbx_001",
                thread_id="thr_001",
                age_minutes=14,
                sender="Elena Vance <ceo@acme-corp.example>",
                subject="Q4 Board Deck Sign-off Needed by 4pm Today",
                plain_body=(
                    "Hi team,\n\nCan you confirm the revised ARR cohort slide before 4pm PST?\n"
                    "Call me at 415-555-0192 if any number looks off.\n\n"
                    "On Dec 12, 2026, Finance Team wrote:\n> Attached preliminary spreadsheet."
                ),
            ),
            _make_raw_msg(
                msg_id="sbx_002",
                thread_id="thr_002",
                age_minutes=27,
                sender="PagerDuty <alerts@pagerduty.com>",
                subject="[CRITICAL] P1 Incident Triggered: checkout-api 5xx > 8%",
                plain_body=(
                    "Incident #49102 triggered on production cluster us-west-2.\n"
                    "Error budget burn rate exceeded threshold. Immediate triage required."
                ),
            ),
            _make_raw_msg(
                msg_id="sbx_003",
                thread_id="thr_003",
                age_minutes=41,
                sender="Google Account Security <no-reply@accounts.google.com>",
                subject="Critical security alert: Suspicious sign-in blocked",
                plain_body=(
                    "Someone tried to sign in with your verification code 482910.\n"
                    "If this wasn't you, review your account activity immediately."
                ),
            ),
            _make_raw_msg(
                msg_id="sbx_004",
                thread_id="thr_004",
                age_minutes=58,
                sender="CloudSec Weekly <marketing@cloudsec-summit.io>",
                subject="Top 5 Cloud Security Breaches of 2026 — Join Our Free Webinar",
                html_body=(
                    "<html><head><style>.btn{color:red}</style></head><body>"
                    "<h2>Stay ahead of attackers</h2><p>Register for our webinar and get 20% off.</p>"
                    "<a href='https://cloudsec-summit.io/unsub'>Unsubscribe</a></body></html>"
                ),
                extra_headers=[
                    {"name": "List-Unsubscribe", "value": "<mailto:unsub@cloudsec-summit.io>"},
                ],
            ),
            _make_raw_msg(
                msg_id="sbx_005",
                thread_id="thr_005",
                age_minutes=75,
                sender="Maya Lin <maya.lin@stripe.com>",
                subject="Final Offer Details - Staff ML Infrastructure Engineer (Respond by Fri)",
                plain_body=(
                    "Great speaking with you after the final panel! Attached are the compensation band "
                    "and equity breakdown. Let us know by Friday 5pm PT if you are ready to sign."
                ),
            ),
            _make_raw_msg(
                msg_id="sbx_006",
                thread_id="thr_006",
                age_minutes=94,
                sender="Growth Hacks <growth-hacks@cold-outreach-blast.example>",
                subject="Unlock 10x Leads with our Offshore Dev Team at $5/hr",
                plain_body=(
                    "Hey there, we guarantee 100% ROI on SEO backlinks and cold outbound pods. "
                    "Reply YES for a quick 15-min calendar link!"
                ),
            ),
            _make_raw_msg(
                msg_id="sbx_007",
                thread_id="thr_007",
                age_minutes=118,
                sender="Stripe Billing <billing@stripe.com>",
                subject="Payment failed for Invoice #INV-8821 — Action required",
                plain_body=(
                    "Your corporate Visa ending in 4242 was declined for Account Number: 993817264.\n"
                    "Please update your payment method within 48 hours to avoid suspension."
                ),
            ),
            _make_raw_msg(
                msg_id="sbx_008",
                thread_id="thr_008",
                age_minutes=145,
                sender="Uber Receipts <receipts@uber.com>",
                subject="Your Wednesday morning trip receipt with Uber",
                plain_body=(
                    "Thanks for riding! Total charged: $28.40.\n"
                    "Trip receipt for SFO Terminal 2 -> Downtown."
                ),
            ),
            _make_raw_msg(
                msg_id="sbx_009",
                thread_id="thr_009",
                age_minutes=180,
                sender="Substack Tech Digest <digest@substack.com>",
                subject="This Week in Systems Engineering #142",
                plain_body=(
                    "Deep dive into DuckDB columnar execution and zero-copy Arrow pipelines.\n"
                    "Read online or click unsubscribe below."
                ),
                extra_headers=[
                    {"name": "List-Unsubscribe", "value": "<https://substack.com/unsub>"},
                    {"name": "Precedence", "value": "bulk"},
                ],
            ),
            _make_raw_msg(
                msg_id="sbx_010",
                thread_id="thr_010",
                age_minutes=215,
                sender="Alex Rivera <arivera@partner-labs.io>",
                subject="Re: DuckDB schema migration & API token rotation",
                plain_body=(
                    "Hey, can you rotate the staging secret before tomorrow's deploy?\n"
                    "Do NOT use Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.exampletoken123 anymore.\n"
                    "My cell is (650) 555-0148 if you need me.\n\n"
                    "-----Original Message-----\nFrom: DevOps\nSent: Yesterday\nSubject: Token audit"
                ),
            ),
            _make_raw_msg(
                msg_id="sbx_011",
                thread_id="thr_011",
                age_minutes=260,
                sender="GitHub <notifications@alerts.github.com>",
                subject="[acme/core] Run failed: main-ci-build (#918)",
                plain_body="Workflow main-ci-build failed on commit a81f3c2 in unit-test job.",
                extra_headers=[{"name": "X-GitHub-Reason", "value": "ci_activity"}],
            ),
            _make_raw_msg(
                msg_id="sbx_012",
                thread_id="thr_012",
                age_minutes=310,
                sender="Prize Vault <winner-claim@prize-vault-now.example>",
                subject="URGENT: Claim your prize or forfeit within 2 hours",
                plain_body="You won a crypto airdrop! Click to claim your prize now.",
            ),
            _make_raw_msg(
                msg_id="sbx_013",
                thread_id="thr_013",
                age_minutes=365,
                sender="Taylor Reed <treed@talent-partner.io>",
                subject="Quick intro — Principal Platform Engineer opportunity",
                plain_body=(
                    "Hi! I came across your open-source work on Python data pipelines. "
                    "Would you be open to chatting next week about a Principal role in SF?"
                ),
            ),
            _make_raw_msg(
                msg_id="sbx_014",
                thread_id="thr_014",
                age_minutes=420,
                sender="Marcus Chen <mchen@client-enterprise.com>",
                subject="Checking in",
                plain_body="Hey, circling back on our note from earlier — let me know thoughts.",
            ),
        ]

    def get_profile(self) -> dict[str, Any]:
        return {
            "emailAddress": "sandbox-inbox@acme-corp.example",
            "historyId": self._history_id,
        }

    def sync_message_ids(
        self,
        *,
        start_history_id: str | None,
        query: str,
        max_results: int,
    ) -> dict[str, Any]:
        ids = list(self._messages.keys())[:max_results]
        return {
            "message_ids": ids,
            "history_id": self._history_id,
            "sync_mode": "history" if start_history_id else "list_full",
        }

    def get_message(self, message_id: str) -> dict[str, Any]:
        return self._messages[message_id]

    def list_labels(self) -> dict[str, str]:
        return dict(self._labels)

    def ensure_labels(self, label_names: list[str]) -> dict[str, str]:
        for name in label_names:
            if name not in self._labels:
                self._labels[name] = name
        return dict(self._labels)

    def modify_message(
        self,
        message_id: str,
        *,
        add_label_ids: list[str],
        remove_label_ids: list[str],
    ) -> list[str]:
        msg = self._messages[message_id]
        current = list(msg.get("labelIds") or [])
        for lbl in add_label_ids:
            if lbl not in current:
                current.append(lbl)
        current = [lbl for lbl in current if lbl not in remove_label_ids]
        msg["labelIds"] = current
        return current
