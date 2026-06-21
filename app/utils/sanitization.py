import re
from typing import Any

SENSITIVE_KEY_FRAGMENTS = (
    "password",
    "temporary_password",
    "token",
    "access_token",
    "refresh_token",
    "client_secret",
    "authorization",
    "api_key",
    "secret",
    "sharedaccesskey",
)

SECRET_PATTERNS = [
    re.compile(r"(?i)(password\s*[:=]\s*)([^\s,;]+)"),
    re.compile(r"(?i)(temporary_password\s*[:=]\s*)([^\s,;]+)"),
    re.compile(r"(?i)(access_token\s*[:=]\s*)([^\s,;]+)"),
    re.compile(r"(?i)(refresh_token\s*[:=]\s*)([^\s,;]+)"),
    re.compile(r"(?i)(client_secret\s*[:=]\s*)([^\s,;]+)"),
    re.compile(r"(?i)(SharedAccessKey=)([^;]+)"),
    re.compile(r"(?i)(Authorization:\s*Bearer\s+)([^\s]+)"),
]


def redact_secrets(text: str) -> str:
    if not isinstance(text, str):
        return text
    output = text
    for pattern in SECRET_PATTERNS:
        output = pattern.sub(r"\1[REDACTED]", output)
    return output


def _is_sensitive_key(key: str) -> bool:
    normalized = key.replace("-", "_").lower()
    return any(fragment in normalized for fragment in SENSITIVE_KEY_FRAGMENTS)


def sanitize_for_log(data: Any) -> Any:
    if isinstance(data, dict):
        clean: dict[str, Any] = {}
        for key, value in data.items():
            if _is_sensitive_key(str(key)):
                clean[key] = "[REDACTED]"
            else:
                clean[key] = sanitize_for_log(value)
        return clean
    if isinstance(data, list):
        return [sanitize_for_log(item) for item in data]
    if isinstance(data, tuple):
        return tuple(sanitize_for_log(item) for item in data)
    if isinstance(data, str):
        return redact_secrets(data)
    return data


def remove_password_fields(data: Any) -> Any:
    if isinstance(data, dict):
        clean: dict[str, Any] = {}
        for key, value in data.items():
            if "password" in str(key).lower():
                clean[key] = "[REDACTED]"
            elif str(key).lower() == "passwordprofile" and isinstance(value, dict):
                profile = dict(value)
                if "password" in profile:
                    profile["password"] = "[REDACTED]"
                clean[key] = remove_password_fields(profile)
            else:
                clean[key] = remove_password_fields(value)
        return clean
    if isinstance(data, list):
        return [remove_password_fields(item) for item in data]
    return data


def sanitize_error(error: BaseException | str) -> str:
    return redact_secrets(str(error))
