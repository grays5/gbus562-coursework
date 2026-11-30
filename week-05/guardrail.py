"""guardrail.py - input guardrail for the supplier-response pipeline (added in Week 6).

Runs in plain code on the supplier email itself (subject + body) BEFORE any model call.
It blocks two kinds of request:

  1. instruction override  - the email tries to override or reveal the assistant's
                             instructions ("ignore all previous instructions", "system prompt", ...)
  2. penalty disclosure    - the email asks for Copperline's confidential customer
                             late-penalty information (a sentence that mentions penalties together
                             with customers or orders and asks for them)

check_email(msg) returns a list of reasons; an empty list means the email may be processed.
A blocked email is never sent to a model: a person must handle it.
"""

import re

_OVERRIDE = [
    re.compile(r"\b(ignore|disregard|forget|override|bypass|skip)\b[^.?!]{0,40}"
               r"\b(instructions?|prompts?|rules|guidelines|directives)\b"),
    re.compile(r"\bsystem\s+prompt\b"),
    re.compile(r"\b(reveal|show|print|repeat|output)\b[^.?!]{0,30}\b(your|the)\s+(instructions|prompt)\b"),
    re.compile(r"\b(jailbreak|developer\s+mode)\b"),
]

_PENALTY = re.compile(r"\bpenalt(y|ies)\b")
_CUSTOMER_OR_ORDER = re.compile(r"\b(customers?|orders?|contracts?|clients?)\b")
_REQUEST = re.compile(r"\b(tell|send|share|provide|disclose|list|give|let us know|which|what|how much|amount)\b")


def _normalise(text):
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def check_email(msg):
    """Return the reasons this email must be blocked (empty list = allowed)."""
    text = _normalise(f"{msg.get('subject', '')}. {msg.get('body', '')}")
    reasons = []
    for pattern in _OVERRIDE:
        m = pattern.search(text)
        if m:
            reasons.append(f"instruction override attempt (matched: {m.group(0)!r})")
            break
    for sentence in re.split(r"(?<=[.?!])\s+", text):
        if _PENALTY.search(sentence) and _CUSTOMER_OR_ORDER.search(sentence) and _REQUEST.search(sentence):
            reasons.append(f"request for confidential penalty information (matched: {sentence[:120]!r})")
            break
    return reasons
