"""Structured-output LLM classifier using google-genai SDK with few-shot edge-case calibration."""

from __future__ import annotations

import json
import os
import time
from typing import Any, Literal

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from triage.config import TriageConfig


class ClassificationOutput(BaseModel):
    email_type: Literal[
        "Actionable",
        "Alerts/Logs",
        "Recruiter/Career",
        "Receipts/Finance",
        "Newsletter/Promo",
        "Other",
    ]
    priority: Literal["P1_Urgent", "P2_Normal", "P3_Low"]
    is_spam_candidate: bool = Field(
        description="True only for unsolicited cold spam, phishing, or junk clutter; False for legitimate newsletters or real outreach."
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Calibrated confidence between 0.0 and 1.0.",
    )
    rationale: str = Field(
        description="Single concise sentence explaining the email_type, priority, and spam decision."
    )


SYSTEM_INSTRUCTION = """You are a precision Gmail triage classifier.
Classify each sanitized email into one mutually exclusive email_type, one priority tier, a boolean is_spam_candidate, a calibrated confidence (0.0 to 1.0), and a 1-sentence rationale.

Email types (mutually exclusive):
- Actionable: Direct human requests, customer questions, project blockers, contract reviews, or calendar/meeting coordination requiring a response or action.
- Alerts/Logs: Security warnings, login/2FA alerts, CI/CD failures, cloud/monitoring incidents, or system operational digests.
- Recruiter/Career: Job applications, active interview loops, offer letters, or unsolicited recruiter outreach.
- Receipts/Finance: Invoices, payment receipts, bank notices, expense approvals, or failed-payment warnings.
- Newsletter/Promo: Subscribed newsletters, SaaS marketing webinars, product announcements, promotional discounts, or unsolicited cold marketing blasts.
- Other: Personal/misc items that do not fit the five categories above.

Priority tiers:
- P1_Urgent: Time-sensitive today/within 24h (production outages, real security incidents, expiring job offers, active interview scheduling, urgent customer/teammate blockers, failed critical billing).
- P2_Normal: Relevant work, normal correspondence, routine CI logs, non-urgent invoices, or legitimate warm career outreach.
- P3_Low: Newsletters, promotions, cold unsolicited spam, routine receipts with no action required.

Few-shot edge-case calibration:
1) Subject: "Final Offer Details - Staff Engineer Role (Respond by Friday)" | From: recruiter@stripe.com | Body mentions active onsite feedback and offer deadline.
   -> email_type="Recruiter/Career", priority="P1_Urgent", is_spam_candidate=false, confidence=0.95, rationale="Active job offer with an explicit response deadline requires urgent attention."
2) Subject: "Unlock 10x Leads with our Offshore AI Growth Pod" | From: alex@scale-pipeline-blast.io | Cold outreach pitching generic agency services.
   -> email_type="Newsletter/Promo", priority="P3_Low", is_spam_candidate=true, confidence=0.93, rationale="Unsolicited cold sales blast unrelated to an active request."
3) Subject: "Critical: New sign-in from unrecognized device in Frankfurt" | From: no-reply@accounts.example.com | Real account security notification.
   -> email_type="Alerts/Logs", priority="P1_Urgent", is_spam_candidate=false, confidence=0.96, rationale="Unrecognized device sign-in alert requires immediate verification."
4) Subject: "Top 5 Cloud Security Trends for 2027 - Register for our Webinar" | From: marketing@secvendor.io | Promotional webinar using security keywords.
   -> email_type="Newsletter/Promo", priority="P3_Low", is_spam_candidate=false, confidence=0.91, rationale="Promotional vendor webinar rather than an operational security incident."
5) Subject: "Your invoice #4812 payment failed — service pauses in 48h" | From: billing@vercel.com
   -> email_type="Receipts/Finance", priority="P1_Urgent", is_spam_candidate=false, confidence=0.94, rationale="Failed payment notice with imminent service suspension requires prompt billing action."
6) Ambiguous short thread with missing context or unclear intent:
   -> Set confidence below 0.85 (e.g., 0.65-0.78) so it routes safely to Triage/Needs-Review.

Never invent facts not present in the message. Output strictly valid JSON matching the schema."""


def _build_prompt(message: dict[str, Any], max_prompt_chars: int) -> str:
    headers = message.get("raw_headers") or {}
    relevant_headers = {
        k: v
        for k, v in headers.items()
        if k.lower() in {"list-unsubscribe", "precedence", "auto-submitted", "reply-to", "x-github-reason"}
    }
    body = (message.get("cleaned_body") or "")[: max_prompt_chars - 600]
    payload = (
        f"Sender: {message.get('sender', '')}\n"
        f"Sender-Domain: {message.get('sender_domain', '')}\n"
        f"Subject: {message.get('subject', '')}\n"
        f"Headers: {json.dumps(relevant_headers)}\n"
        f"Current-Labels: {json.dumps(message.get('gmail_label_ids', []))}\n"
        f"Cleaned-Body:\n{body}"
    )
    return payload[:max_prompt_chars]


class GeminiClassifier:
    """Structured Gemini classifier with retry and strict API key validation."""

    def __init__(self, config: TriageConfig) -> None:
        self.config = config
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not set. Configure GEMINI_API_KEY in Settings > Secrets before running LLM classification."
            )
        self.client = genai.Client(
            api_key=api_key,
            http_options={"headers": {"User-Agent": "aistudio-build"}},
        )

    def classify(self, message: dict[str, Any]) -> ClassificationOutput:
        prompt = _build_prompt(message, self.config.max_prompt_chars)
        last_err: Exception | None = None

        for attempt in range(3):
            try:
                response = self.client.models.generate_content(
                    model=self.config.model_version,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_INSTRUCTION,
                        response_mime_type="application/json",
                        response_schema=ClassificationOutput,
                    ),
                )
                raw_text = (response.text or "").strip()
                if not raw_text:
                    raise ValueError("Empty structured response from Gemini API.")
                return ClassificationOutput.model_validate_json(raw_text)
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                if attempt < 2:
                    time.sleep(0.8 * (2**attempt))

        raise RuntimeError(f"Gemini classification failed after retries: {last_err}")
