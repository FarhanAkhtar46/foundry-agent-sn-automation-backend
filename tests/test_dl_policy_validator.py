from app.services.dl_policy_validator import DLPolicyValidator


def _dl_request(**overrides) -> dict:
    base = {
        "display_name": "IT-Support-DL",
        "owners": ["jane@example.com"],
        "members": ["a@example.com", "b@example.com"],
    }
    base.update(overrides)
    return base


def test_propose_round_allows_valid_request_without_executing():
    result = DLPolicyValidator().evaluate(_dl_request(), action="dl_creation", approval_confirmed=False)
    assert result.allowed is True
    assert result.reason == "propose_only_awaiting_approval"


def test_propose_round_blocks_missing_name():
    result = DLPolicyValidator().evaluate(_dl_request(display_name=""), action="dl_creation", approval_confirmed=False)
    assert result.allowed is False
    assert "dl_name_missing" in result.failed_rules


def test_blocked_keyword_in_name():
    result = DLPolicyValidator().evaluate(
        _dl_request(display_name="All-Staff Announcements"),
        action="dl_creation",
        approval_confirmed=True,
    )
    assert result.allowed is False
    assert "dl_name_blocked_keyword" in result.failed_rules
    assert result.risk_level == "high"


def test_member_count_exceeds_limit():
    result = DLPolicyValidator().evaluate(
        _dl_request(members=[f"user{i}@example.com" for i in range(100)]),
        action="dl_creation",
        approval_confirmed=True,
    )
    assert result.allowed is False
    assert "member_count_exceeds_automation_limit" in result.failed_rules


def test_execution_round_allows_valid_request():
    result = DLPolicyValidator().evaluate(_dl_request(), action="dl_creation", approval_confirmed=True)
    assert result.allowed is True
    assert result.reason == "allowed"


def test_existing_name_conflict_blocks_execution():
    result = DLPolicyValidator().evaluate(
        _dl_request(),
        action="dl_creation",
        approval_confirmed=True,
        existing_dl_name_conflict=True,
    )
    assert result.allowed is False
    assert "dl_name_already_exists" in result.failed_rules


def test_privileged_requester_blocks_execution():
    result = DLPolicyValidator().evaluate(
        _dl_request(),
        action="dl_creation",
        approval_confirmed=True,
        privileged_result={"is_privileged": True},
    )
    assert result.allowed is False
    assert "privileged_requester_blocked" in result.failed_rules


def test_action_out_of_scope():
    result = DLPolicyValidator().evaluate(_dl_request(), action="unknown_action", approval_confirmed=True)
    assert result.allowed is False
    assert "action_out_of_scope" in result.failed_rules
