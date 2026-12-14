"""Screen model inputs and prepared examples for common secret formats."""
import re
from collections import Counter

PATTERNS = {
    "credential": r"(?:sk-(?:proj-|ant-)?|xox[baprs]-|gh[pousr]_|AIza|AKIA|ASIA|hf_|pplx-|nvapi-)[A-Za-z0-9_-]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "password": r"""(?i)(?:password|passwd|비밀번호|암호)\s*(?:[:=]|은|는)\s*["']?[A-Za-z0-9!@#$%^&*_+./-]{4,}""",
    "token": r"""(?i)(?:bearer\s+|(?:api[ _-]?key|secret|(?:access|refresh|session)[ _-]?token|토큰|인증키|키)\s*[:=]\s*)["']?[A-Za-z0-9_.+/=-]{12,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+""",
    "resident_number": r"(?<![A-Za-z0-9])\d{6}[ -]?[1-8]\d{6}(?![A-Za-z0-9])",
    "card_number": r"(?<![A-Za-z0-9])(?:\d[ -]?){12,18}\d(?![A-Za-z0-9])",
    "one_time_code": r"(?i)(?:OTP|one[ -]time (?:code|password)|verification code|인증\s*(?:코드|번호)|일회용\s*(?:코드|번호)|보안\s*코드)\s*(?:(?:is|는|은|[:=])\s*)?\d{4,10}(?!\d)|^\s*\d{4,8}\s*$",
    "activation_code": r"(?<![A-Za-z0-9])(?=[A-Z0-9]{16}(?![A-Za-z0-9]))(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*\d[A-Z0-9]*\d)[A-Z0-9]{16}",
    "email": r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
    "international_phone": r"(?<![\w])\+\d{1,3}[ -]+(?:\(\d{2,4}\)|\d{2,4})[ -]+\d{2,4}[ -]+\d{4}(?!\d)",
    "phone": r"(?<![A-Za-z0-9])(?:\+82[ -]?)?0?1[016789][ -]?\d{3,4}[ -]?\d{4}(?![A-Za-z0-9])",
    "url": r"https?://[^\s<>\"'\])]+",
}
RULES = {kind: re.compile(pattern) for kind, pattern in PATTERNS.items()}


def screen(value, counts):
    if isinstance(value, dict):
        return {screen(k, counts): screen(v, counts) for k, v in value.items()}
    if isinstance(value, list):
        return [screen(item, counts) for item in value]
    if not isinstance(value, str):
        return value
    for kind, pattern in RULES.items():
        value, count = pattern.subn(f"[{kind}]", value)
        if count:
            counts[kind] += count
    return value


def assert_clean(value, allow_contacts=False):
    counts = Counter()
    screen(value, counts)
    if allow_contacts:
        for field in ("email", "phone", "url"):
            counts.pop(field, None)
    if counts:
        raise ValueError("입력에서 가려야 할 항목이 발견됐습니다. " + ", ".join(sorted(counts)))
