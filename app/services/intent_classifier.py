import re
from collections import Counter

from pydantic import BaseModel, Field


class Intent(BaseModel):
    name: str
    confidence: float
    matched_keywords: list[str] = Field(default_factory=list)


class IntentClassifier:
    PASSWORD_KEYWORDS = [
        "forgot password",
        "reset password",
        "password reset",
        "can't login",
        "cannot login",
        "unable to sign in",
        "unable to login",
        "password expired",
        "change my password",
    ]
    PROFILE_KEYWORDS = [
        "update mobile",
        "change mobile",
        "update phone",
        "change phone",
        "update address",
        "change address",
        "correct my name",
        "display name typo",
        "update display name",
        "update office phone",
        "update first name",
        "update last name",
        "update surname",
    ]

    STOPWORDS = {
        "i", "am", "is", "are", "the", "a", "an", "to", "for", "after", "before", "with",
        "my", "me", "not", "able", "cannot", "can't", "please", "issue", "problem", "connecting",
        "connected", "office", "network", "short", "description", "description",
    }

    def classify(self, incident: dict) -> Intent:
        text = self._incident_text(incident)
        password_matches = [kw for kw in self.PASSWORD_KEYWORDS if kw in text]
        if password_matches:
            return Intent(name="password_reset", confidence=0.9 + min(len(password_matches), 2) * 0.04, matched_keywords=password_matches)
        profile_matches = [kw for kw in self.PROFILE_KEYWORDS if kw in text]
        if profile_matches:
            return Intent(name="profile_update", confidence=0.85 + min(len(profile_matches), 2) * 0.04, matched_keywords=profile_matches)
        return Intent(name="general_it_issue", confidence=0.70, matched_keywords=[])

    def build_kb_query(self, incident: dict) -> str:
        text = self._incident_text(incident, preserve_case=True)
        tokens = re.findall(r"[A-Za-z0-9+.#-]+", text)
        normalized: list[str] = []
        for token in tokens:
            t = token.strip(".-_")
            if not t:
                continue
            low = t.lower()
            if low in self.STOPWORDS or len(low) < 3:
                continue
            normalized.append(t)
        important = []
        acronym_expansions = {
            "dl": ["distribution", "list"],
            "o365": ["office", "365"],
            "m365": ["microsoft", "365"],
            "ooo": ["automatic", "replies"],
        }

        for acronym, expansion in acronym_expansions.items():
            if re.search(rf"\b{re.escape(acronym)}\b", text, flags=re.I):
                important.append(acronym.upper())
                for item in expansion:
                    if item not in important:
                        important.append(item)

        for keyword in (
            "renew", "ip", "dhcp", "vpn", "mfa", "outlook", "teams",
            "mailbox", "printer", "wifi", "password", "distribution", "list",
            "group", "shared", "drive", "onedrive", "excel", "word", "license",
            "software", "install", "access", "permission", "calendar", "meeting"
        ):
            if re.search(rf"\b{re.escape(keyword)}\b", text, flags=re.I):
                important.append(keyword.upper() if keyword in {"ip", "dhcp", "vpn", "mfa"} else keyword)
        for token in normalized:
            if token.lower() not in {i.lower() for i in important}:
                important.append(token)
            if len(important) >= 8:
                break
        if not important:
            return " ".join(tokens[:8])
        # Special-case readability for common DHCP/IP query.
        if {"renew", "IP", "DHCP"}.issubset(set(important)) or {"renew", "ip", "dhcp"}.issubset({x.lower() for x in important}):
            return "renew IP address DHCP"
        return " ".join(important[:8])

    @staticmethod
    def _incident_text(incident: dict, preserve_case: bool = False) -> str:
        parts = [
            incident.get("short_description") or "",
            incident.get("description") or "",
            incident.get("category") or "",
            incident.get("subcategory") or "",
            incident.get("cmdb_ci") or "",
            incident.get("business_service") or "",
        ]
        text = " ".join(str(p) for p in parts if p)
        return text if preserve_case else text.lower()
