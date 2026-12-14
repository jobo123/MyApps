"""MIME body extraction, HTML stripping, quote removal, compaction, truncation, and PII scrubbing."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from email.utils import parseaddr
from typing import Any

from bs4 import BeautifulSoup

SAFE_HEADER_KEYS = {
    "from",
    "to",
    "reply-to",
    "subject",
    "date",
    "list-unsubscribe",
    "list-id",
    "precedence",
    "auto-submitted",
    "x-mailer",
    "x-github-reason",
    "authentication-results",
}

_REPLY_MARKER_PATTERNS = [
    re.compile(r"\r?\nOn .+?\bwrote:\s*\r?\n.*", re.DOTALL | re.IGNORECASE),
    re.compile(r"\r?\n-{2,}\s*Original Message\s*-{2,}.*", re.DOTALL | re.IGNORECASE),
    re.compile(r"\r?\n_{5,}\s*\r?\nFrom:.*", re.DOTALL | re.IGNORECASE),
    re.compile(
        r"\r?\nFrom:\s+.+?\r?\nSent:\s+.+?\r?\nTo:\s+.+?\r?\nSubject:.*",
        re.DOTALL | re.IGNORECASE,
    ),
]

_MOBILE_SIG_RE = re.compile(
    r"\r?\nSent from my (?:iPhone|iPad|Android|Pixel|Galaxy).*$",
    re.IGNORECASE | re.DOTALL,
)

# PII scrubbing rules applied before storage or LLM calls
_OTP_RE = re.compile(
    r"(?i)\b((?:verification|security|login|one[- ]time|2fa|mfa|auth(?:entication)?)\s*(?:code|pin|otp)|otp|passcode)\b"
    r"(\s*(?:is|:|=|-|#)?\s*)(\d{4,8})\b"
)
_STANDALONE_OTP_RE = re.compile(
    r"(?i)\b(enter\s+(?:this\s+)?code\s*[:\-]?\s*)(\d{4,8})\b"
)
_BEARER_TOKEN_RE = re.compile(
    r"(?i)\b(Bearer\s+)[A-Za-z0-9\-._~+/]+=*"
)
_SECRET_KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|"
    r"xox[baprs]-[A-Za-z0-9\-]{12,}|AIza[0-9A-Za-z\-_]{25,}|AKIA[0-9A-Z]{16})\b"
)
_TOKEN_PARAM_RE = re.compile(
    r"(?i)\b((?:access_token|refresh_token|api_key|apikey|secret|token)\s*[=:]\s*)([A-Za-z0-9\-._~+/]{12,}=*)"
)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_ACCOUNT_NUMBER_RE = re.compile(
    r"(?i)\b((?:account|acct|routing|iban|card)\s*(?:number|no\.?|#)?\s*[:#\-]?\s*)([A-Z0-9\-]{6,20})\b"
)
_CARD_PAN_RE = re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}(?!\d)"
)


@dataclass(frozen=True)
class CleanedMessage:
    message_id: str
    thread_id: str
    internal_date_ms: int
    sender: str
    sender_email: str
    sender_domain: str
    subject: str
    snippet: str
    cleaned_body: str
    headers: dict[str, str]
    gmail_label_ids: list[str]
    pii_redactions_count: int
    pii_types: list[str]


def _decode_b64url(data: str | None) -> str:
    if not data:
        return ""
    padded = data + "=" * (-len(data) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        return raw.decode("utf-8", errors="replace")
    except Exception:
        return ""


def strip_html(html_text: str) -> str:
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "head", "noscript", "svg"]):
        tag.decompose()
    text = soup.get_text(separator="\n")
    return text


def extract_best_body(payload: dict[str, Any]) -> str:
    """Walk MIME parts recursively, preferring text/plain over stripped text/html."""
    plain_parts: list[str] = []
    html_parts: list[str] = []

    def _walk(part: dict[str, Any]) -> None:
        mime = (part.get("mimeType") or "").lower()
        body_data = (part.get("body") or {}).get("data")
        if mime == "text/plain" and body_data:
            plain_parts.append(_decode_b64url(body_data))
        elif mime == "text/html" and body_data:
            html_parts.append(_decode_b64url(body_data))

        for child in part.get("parts") or []:
            _walk(child)

    _walk(payload)

    if plain_parts:
        joined = "\n\n".join(p for p in plain_parts if p.strip())
        if joined.strip():
            return joined

    if html_parts:
        joined_html = "\n\n".join(h for h in html_parts if h.strip())
        return strip_html(joined_html)

    direct_data = (payload.get("body") or {}).get("data")
    if direct_data:
        decoded = _decode_b64url(direct_data)
        if "<html" in decoded.lower() or "<body" in decoded.lower():
            return strip_html(decoded)
        return decoded

    return ""


def strip_quoted_replies(text: str) -> str:
    cleaned = text
    for pattern in _REPLY_MARKER_PATTERNS:
        cleaned = pattern.sub("", cleaned)

    lines = [
        line for line in cleaned.splitlines() if not line.lstrip().startswith(">")
    ]
    cleaned = "\n".join(lines)
    cleaned = _MOBILE_SIG_RE.sub("", cleaned)
    return cleaned


def compact_whitespace(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def scrub_pii(text: str) -> tuple[str, int, list[str]]:
    """Redact OTPs, tokens/secrets, SSNs, account/card numbers, and personal phone numbers."""
    redactions = 0
    types_found: set[str] = set()

    def _sub(
        pattern: re.Pattern[str],
        repl: Any,
        pii_label: str,
        value: str,
    ) -> str:
        nonlocal redactions
        new_val, count = pattern.subn(repl, value)
        if count > 0:
            redactions += count
            types_found.add(pii_label)
        return new_val

    out = text
    out = _sub(_OTP_RE, r"\1\2[REDACTED_OTP]", "otp_code", out)
    out = _sub(_STANDALONE_OTP_RE, r"\1[REDACTED_OTP]", "otp_code", out)
    out = _sub(_BEARER_TOKEN_RE, r"\1[REDACTED_TOKEN]", "auth_token", out)
    out = _sub(_SECRET_KEY_RE, "[REDACTED_SECRET]", "api_secret", out)
    out = _sub(_TOKEN_PARAM_RE, r"\1[REDACTED_TOKEN]", "auth_token", out)
    out = _sub(_SSN_RE, "[REDACTED_SSN]", "ssn", out)
    out = _sub(_CARD_PAN_RE, "[REDACTED_CARD]", "card_number", out)
    out = _sub(_ACCOUNT_NUMBER_RE, r"\1[REDACTED_ACCOUNT]", "account_number", out)
    out = _sub(_PHONE_RE, "[REDACTED_PHONE]", "phone_number", out)

    return out, redactions, sorted(types_found)


def truncate_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    cutoff = max(0, max_chars - 24)
    return text[:cutoff].rstrip() + "\n...[truncated]"


def extract_headers(payload: dict[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for item in payload.get("headers") or []:
        name = (item.get("name") or "").strip()
        value = (item.get("value") or "").strip()
        if name.lower() in SAFE_HEADER_KEYS and value:
            headers[name] = value
    return headers


def _find_header(headers: dict[str, str], target: str) -> str:
    t_lower = target.lower()
    for k, v in headers.items():
        if k.lower() == t_lower:
            return v
    return ""


def clean_gmail_message(
    raw_msg: dict[str, Any],
    *,
    max_body_chars: int = 4000,
    max_subject_chars: int = 240,
) -> CleanedMessage:
    """Clean, compact, truncate, and PII-scrub a raw Gmail API message payload."""
    payload = raw_msg.get("payload") or {}
    headers = extract_headers(payload)

    raw_from = _find_header(headers, "From")
    _, parsed_email = parseaddr(raw_from)
    sender_email = parsed_email.lower().strip()
    sender_domain = sender_email.split("@", 1)[1] if "@" in sender_email else ""

    raw_subject = _find_header(headers, "Subject") or "(No Subject)"
    scrubbed_subject, subj_redactions, subj_pii = scrub_pii(
        compact_whitespace(raw_subject)
    )
    subject = truncate_text(scrubbed_subject, max_subject_chars)

    raw_snippet = raw_msg.get("snippet") or ""
    scrubbed_snippet, snip_redactions, snip_pii = scrub_pii(
        compact_whitespace(raw_snippet)
    )
    snippet = truncate_text(scrubbed_snippet, 300)

    extracted = extract_best_body(payload)
    if not extracted.strip() and raw_snippet:
        extracted = raw_snippet

    no_quotes = strip_quoted_replies(extracted)
    compacted = compact_whitespace(no_quotes)
    scrubbed_body, body_redactions, body_pii = scrub_pii(compacted)
    cleaned_body = truncate_text(scrubbed_body, max_body_chars)

    all_pii_types = sorted(set(subj_pii + snip_pii + body_pii))
    total_redactions = subj_redactions + snip_redactions + body_redactions

    internal_ms = int(raw_msg.get("internalDate") or 0)
    return CleanedMessage(
        message_id=str(raw_msg["id"]),
        thread_id=str(raw_msg.get("threadId") or raw_msg["id"]),
        internal_date_ms=internal_ms,
        sender=raw_from or sender_email or "unknown",
        sender_email=sender_email,
        sender_domain=sender_domain,
        subject=subject,
        snippet=snippet,
        cleaned_body=cleaned_body,
        headers=headers,
        gmail_label_ids=list(raw_msg.get("labelIds") or []),
        pii_redactions_count=total_redactions,
        pii_types=all_pii_types,
    )
