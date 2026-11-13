"""Patterns for filtering sensitive context from review labels."""

import re

SENSITIVE_RE = re.compile(
    r"\b(password|passcode|verification code|one.time code|recovery key|"
    r"credit card|bank account|social security|api key|keychain|1password|"
    r"bitwarden|dashlane|proton pass|suicid(?:e|al)|self.harm|kill myself|hurt myself)\b",
    re.IGNORECASE,
)
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
