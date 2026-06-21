from app.services.kb_classifier import KBClassifier


def test_customer_safe_article():
    article = {"workflow_state": "published", "tags": "customer_visible self_service", "text": "Restart VPN client and sign in again."}
    c = KBClassifier().classify(article, 0.91)
    assert c.final_classification == "customer_safe"


def test_internal_article():
    article = {"workflow_state": "published", "tags": "internal_only admin_steps", "text": "Open admin portal and unlock user."}
    c = KBClassifier().classify(article, 0.82)
    assert c.final_classification == "internal_only"


def test_unsafe_article():
    article = {"workflow_state": "published", "text": "password: Welcome123"}
    c = KBClassifier().classify(article, 0.99)
    assert c.final_classification == "unsafe"
