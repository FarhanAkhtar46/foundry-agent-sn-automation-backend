from app.services.intent_classifier import IntentClassifier


def test_password_detection():
    intent = IntentClassifier().classify({"short_description": "Need password reset", "description": ""})
    assert intent.name == "password_reset"


def test_profile_detection():
    intent = IntentClassifier().classify({"short_description": "", "description": "Please update mobile number to +919876543210"})
    assert intent.name == "profile_update"


def test_kb_query_uses_description_for_dhcp():
    query = IntentClassifier().build_kb_query({"short_description": "Network issue", "description": "I am not able to renew my IP address after connecting to office network. DHCP request failed."})
    assert query == "renew IP address DHCP"
