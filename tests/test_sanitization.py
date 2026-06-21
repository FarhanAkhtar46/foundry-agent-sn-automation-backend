from app.utils.sanitization import redact_secrets, sanitize_for_log, remove_password_fields


def test_redact_text():
    assert "mysecret" not in redact_secrets("password: mysecret")


def test_sanitize_nested():
    data = sanitize_for_log({"token": "abc", "nested": {"client_secret": "s"}})
    assert data["token"] == "[REDACTED]"
    assert data["nested"]["client_secret"] == "[REDACTED]"


def test_remove_password_profile():
    data = remove_password_fields({"passwordProfile": {"password": "x", "forceChangePasswordNextSignIn": True}})
    assert data["passwordProfile"]["password"] == "[REDACTED]"
