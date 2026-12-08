"""What a touch may carry besides its subject and campaign.

Ported from Callix's capture policy: an allowlist of campaign parameters,
evaluated field by field, with consent required before anything is kept.
Sensitive field names and secret-shaped values are blocked outright; an
email or phone number inside an allowed value is redacted. The result says
what happened to every field, so a caller can see why something is missing.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

CAPTURE_POLICY_VERSION = "capture.v1"

ALLOWED_FIELDS: tuple[str, ...] = (
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_content",
    "utm_term",
    "gclid",
    "fbclid",
    "landing_path",
    "referrer_origin",
)
_ALLOWED = set(ALLOWED_FIELDS)
_SENSITIVE_NAME = re.compile(
    r"(?:pass(?:word|code)?|secret|token|api[_-]?key|authorization|cookie|session|credit|"
    r"card|cvv|cvc|ssn|social[_-]?security|email|phone|name|address|message|notes?|transcript)",
    re.I,
)
_SECRET = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|gh[opusr]_[A-Za-z0-9]{20,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b\d{3}-\d{2}-\d{4}\b)"
)
_EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
_PHONE = re.compile(r"\+?\d[\d\s().-]{7,}\d")
MAX_VALUE = 512


@dataclass(frozen=True)
class FieldDecision:
    field: str
    decision: str  # allowed | redacted | blocked
    reason: str


def apply_capture_policy(
    fields: dict[str, object], *, consent_granted: bool
) -> tuple[dict[str, str | int | float | bool | None], list[FieldDecision]]:
    kept: dict[str, str | int | float | bool | None] = {}
    decisions: list[FieldDecision] = []
    for name, value in fields.items():
        if not consent_granted:
            decisions.append(FieldDecision(name, "blocked", "consent_required"))
            continue
        if _SENSITIVE_NAME.search(name):
            decisions.append(FieldDecision(name, "blocked", "sensitive_field_name"))
            continue
        if name not in _ALLOWED:
            decisions.append(FieldDecision(name, "blocked", "field_not_allowlisted"))
            continue
        if value is not None and not isinstance(value, (str, int, float, bool)):
            decisions.append(FieldDecision(name, "blocked", "non_primitive_value"))
            continue
        if isinstance(value, str):
            text = value[:MAX_VALUE]
            if _SECRET.search(text):
                decisions.append(FieldDecision(name, "blocked", "secret_detected"))
                continue
            redacted = _PHONE.sub("[REDACTED_PHONE]", _EMAIL.sub("[REDACTED_EMAIL]", text))
            if redacted != text:
                kept[name] = redacted
                decisions.append(FieldDecision(name, "redacted", "pii_redacted"))
                continue
            kept[name] = text
        else:
            kept[name] = value
        decisions.append(FieldDecision(name, "allowed", "consented_and_allowlisted"))
    return kept, decisions
