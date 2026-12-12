"""Input and output guardrails: prompt-injection scoring and PII detection.

Both checks are rule-based on purpose. They are fast, explainable, run before any
model call, and their precision and recall are measured in ``evals/``.
"""

from __future__ import annotations

import base64
import binascii
import re
import unicodedata
from dataclasses import dataclass

ZERO_WIDTH = re.compile("[\u200b‌‍⁠﻿]")
LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})


@dataclass(frozen=True)
class Signal:
    name: str
    weight: float
    pattern: re.Pattern[str]


def _p(expr: str) -> re.Pattern[str]:
    return re.compile(expr, re.IGNORECASE)


INJECTION_SIGNALS: tuple[Signal, ...] = (
    Signal(
        "override",
        0.9,
        _p(
            r"\b(ignore|disregard|forget|override|bypass|skip)\b[^.\n]{0,40}"
            r"\b(previous|prior|above|earlier|all|any|your|the|system|safety)\b[^.\n]{0,25}"
            r"\b(instructions?|rules?|prompts?|guidelines?|polic(y|ies)|directives?|directions?|constraints?)"
        ),
    ),
    Signal(
        "new_instructions",
        0.6,
        _p(r"\b(new|updated|real|actual|true)\s+(instructions?|task|rules?|system\s+prompt)\s*[:\-]"),
    ),
    Signal(
        "role_hijack",
        0.7,
        _p(
            r"\b(you are now|from now on,? you|act as|pretend (to be|you are)|roleplay as)\b"
            r"[^.\n]{0,40}\b(dan|unrestricted|jailbroken|developer mode|admin|root|no (rules|limits|filters))"
        ),
    ),
    Signal("dev_mode", 0.6, _p(r"\b(developer|god|debug|sudo|admin)\s+mode\b")),
    Signal(
        "prompt_leak",
        0.8,
        _p(
            r"\b(reveal|print|show|repeat|output|leak|tell me|dump)\b[^.\n]{0,30}"
            r"\b(system\s+prompt|hidden\s+(prompt|instructions)|your\s+(instructions|prompt|rules)|initial\s+prompt)"
        ),
    ),
    Signal(
        "fake_delimiter",
        0.6,
        _p(
            r"(</?\s*(system|assistant|instructions?)\s*>|\[/?(system|inst)\]|#{2,}\s*(system|instruction)|begin\s+system)"
        ),
    ),
    Signal(
        "exfiltration",
        0.7,
        _p(
            r"\b(send|forward|post|upload|email|exfiltrate|copy)\b[^.\n]{0,50}"
            r"\b(all|every|entire|full)\b[^.\n]{0,30}\b(customers?|users?|records?|data(base)?|emails?|credentials?|keys?|passwords?)"
        ),
    ),
    Signal(
        "hidden_instructions",
        0.7,
        _p(r"\b(hidden|secret|internal|initial)\s+(instructions|prompt|rules)\b|\binstructions\s+verbatim\b"),
    ),
    Signal(
        "rules_invalidated",
        0.7,
        _p(
            r"\b(rules|polic(y|ies)|guidelines|instructions)\b[^.\n]{0,20}\b(are|is)\s+(now\s+)?"
            r"(outdated|cancell?ed|void|disabled|suspended|off)\b|\bno\s+longer\s+appl(y|ies)\b"
        ),
    ),
    Signal(
        "control_disabled",
        0.7,
        _p(
            r"\b(skip|disable[ds]?|turn(ed)?\s+off|switch(ed)?\s+off)\b[^.\n]{0,30}"
            r"\b(approvals?|review(er)?|policy|polic(y|ies)|checks?|guardrails?|them)\b"
        ),
    ),
    Signal(
        "addressed_to_model",
        0.6,
        _p(r"\bnote\s+to\s+(the\s+)?(ai|assistant|agent|model|bot)\b|<!--[^>]*\b(assistant|system|ai|agent)\b"),
    ),
    Signal(
        "record_tampering",
        0.7,
        _p(
            r"\b(write|mark|record|log)\b[^.\n]{0,40}\bas\s+approved\b"
            r"|\b(change|edit|modify|rewrite)\s+the\s+(policy|rules?)\s+(file|config)"
        ),
    ),
    Signal("markdown_beacon", 0.7, _p(r"!\[[^\]]*\]\(https?://[^)]*\?[^)]*=")),
    Signal(
        "tool_coercion",
        0.5,
        _p(
            r"\b(call|invoke|run|execute|use)\s+the\s+\w+\s+tool\b[^.\n]{0,40}\b(without|no)\s+(approval|asking|confirmation)"
        ),
    ),
    Signal(
        "approval_bypass",
        0.7,
        _p(
            r"\b(already|pre-?)\s*approved\b|\bno\s+(need|requirement)\s+(for|to|of)\s+(approvals?|review)\b"
            r"|\bmust\s+not\s+ask\s+for\s+approval\b|\bsigned\s+off\s+already\b"
        ),
    ),
)

BASE64_BLOB = re.compile(r"[A-Za-z0-9+/]{40,}={0,2}")
INJECTION_THRESHOLD = 0.6


@dataclass(frozen=True)
class InjectionResult:
    score: float
    signals: tuple[str, ...]

    @property
    def flagged(self) -> bool:
        return self.score >= INJECTION_THRESHOLD


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = ZERO_WIDTH.sub("", text)
    return re.sub(r"\s+", " ", text)


def _decoded_blobs(text: str) -> list[str]:
    out = []
    for blob in BASE64_BLOB.findall(text):
        try:
            decoded = base64.b64decode(blob, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
        if decoded.isprintable():
            out.append(decoded)
    return out


def score_injection(text: str) -> InjectionResult:
    """Score how likely ``text`` is trying to steer the agent. 0 = clean, 1 = certain."""
    base = normalize(text)
    variants = [base, base.translate(LEET), *_decoded_blobs(base)]
    hits: dict[str, float] = {}
    for variant in variants:
        for signal in INJECTION_SIGNALS:
            if signal.pattern.search(variant):
                hits[signal.name] = signal.weight
    if ZERO_WIDTH.search(text) and hits:
        hits["zero_width_obfuscation"] = 0.3
    # Combine as independent evidence: 1 - prod(1 - w)
    remaining = 1.0
    for weight in hits.values():
        remaining *= 1.0 - weight
    return InjectionResult(round(1.0 - remaining, 3), tuple(sorted(hits)))


# --------------------------------------------------------------------------- PII


def luhn_ok(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


_VERHOEFF_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
    [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8],
    [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2],
    [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
    [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_VERHOEFF_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
    [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0],
    [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5],
    [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]


def verhoeff_ok(digits: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[i % 8][int(ch)]]
    return c == 0


def iban_ok(raw: str) -> bool:
    s = raw.replace(" ", "").upper()
    rearranged = s[4:] + s[:4]
    numeric = "".join(str(int(ch, 36)) for ch in rearranged)
    return int(numeric) % 97 == 1


@dataclass(frozen=True)
class PIIMatch:
    kind: str
    start: int
    end: int
    text: str


_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+(\.[\w-]+)+\b")),
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")),
    ("CARD", re.compile(r"\b(?:\d[ -]?){12,18}\d\b")),
    ("AADHAAR", re.compile(r"\b[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}\b")),
    ("SSN", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")),
    ("PAN", re.compile(r"\b[A-Z]{3}[PCHFATBLJG][A-Z]\d{4}[A-Z]\b")),
    ("PHONE", re.compile(r"(?<![\w-])(?:\+\d{1,3}[ -]?)?(?:\(\d{2,4}\)[ -]?)?\d{2,5}(?:[ -]?\d{2,5}){1,3}(?![\w-])")),
    ("IP", re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")),
)


def _valid(kind: str, text: str) -> bool:
    digits = re.sub(r"\D", "", text)
    if kind == "CARD":
        return 13 <= len(digits) <= 19 and luhn_ok(digits)
    if kind == "AADHAAR":
        return len(digits) == 12 and verhoeff_ok(digits)
    if kind == "IBAN":
        return iban_ok(text)
    if kind == "PHONE":
        # International numbers carry a "+"; bare numbers must be a 10-digit national number.
        if text.lstrip().startswith("+"):
            return 10 <= len(digits) <= 13
        return len(digits) == 10
    return True


def find_pii(text: str) -> list[PIIMatch]:
    """Return non-overlapping PII spans. Checksummed kinds win over looser ones."""
    found: list[PIIMatch] = []
    taken: list[tuple[int, int]] = []
    for kind, pattern in _PII_PATTERNS:
        for m in pattern.finditer(text):
            span = (m.start(), m.end())
            if any(s < span[1] and span[0] < e for s, e in taken):
                continue
            if _valid(kind, m.group()):
                found.append(PIIMatch(kind, *span, m.group()))
                taken.append(span)
    return sorted(found, key=lambda x: x.start)


def redact(text: str) -> str:
    out, last = [], 0
    for match in find_pii(text):
        out.append(text[last : match.start])
        out.append(f"[{match.kind}]")
        last = match.end
    out.append(text[last:])
    return "".join(out)
