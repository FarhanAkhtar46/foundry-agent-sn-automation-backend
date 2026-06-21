from app.services.policy_engine import PolicyEngine


def test_policy_allows_low_risk():
    res = PolicyEngine().evaluate({"state": "New", "priority": "3", "category": "access", "assignment_group": "service-desk"})
    assert res.allowed


def test_policy_blocks_p1():
    res = PolicyEngine().evaluate({"state": "New", "priority": "1", "category": "access", "assignment_group": "service-desk"})
    assert not res.allowed
    assert "priority_blocked" in res.failed_rules


def test_policy_blocks_security_keyword():
    res = PolicyEngine().evaluate({"state": "New", "priority": "3", "short_description": "compromised account", "category": "access", "assignment_group": "service-desk"})
    assert not res.allowed
    assert "security_keyword" in res.failed_rules


def test_policy_blocks_identity_mismatch_for_entra_action():
    res = PolicyEngine().evaluate({"state": "New", "priority": "3", "category": "access", "assignment_group": "service-desk"}, caller={"email": "a@example.com"}, action="password_reset", authenticated_user_upn="b@example.com", strict_identity=True)
    assert not res.allowed
    assert "identity_mismatch" in res.failed_rules
