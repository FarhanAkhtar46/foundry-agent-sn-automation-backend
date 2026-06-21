from __future__ import annotations

import html
import re
from typing import Any

from app.services.intent_classifier import IntentClassifier


class KBSearchService:
    """
    Search and rank ServiceNow KB articles for incident automation.

    Important:
    - ServiceNow search should return candidates.
    - This service ranks candidates locally.
    - Do not depend only on kb_category, because ServiceNow KB category may be "How To"
      while the incident category may be "network".
    """

    CUSTOMER_SAFE_MARKERS = {
        "customer_visible",
        "self_service",
        "self-service",
        "public",
        "customer_safe",
        "customer-facing",
        "customer_facing",
    }

    INTERNAL_MARKERS = {
        "internal_only",
        "agent_only",
        "admin_steps",
        "restricted",
        "internal",
    }

    STOP_WORDS = {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "but",
        "by",
        "can",
        "cannot",
        "cant",
        "could",
        "for",
        "from",
        "have",
        "i",
        "in",
        "is",
        "it",
        "my",
        "not",
        "of",
        "on",
        "or",
        "please",
        "the",
        "this",
        "to",
        "with",
        "working",
        "issue",
        "problem",
        "help",
        "unable",
        "able",
    }

    def __init__(self, servicenow_client) -> None:
        self.sn = servicenow_client
        self.intent_classifier = IntentClassifier()

    def build_query(self, incident: dict[str, Any]) -> str:
        """
        Build a KB query from the incident.

        This delegates to IntentClassifier because that already contains logic to
        convert descriptions like:
        "I am not able to renew my IP address. DHCP request failed."
        into:
        "renew IP address DHCP"
        """

        return self.intent_classifier.build_kb_query(incident)

    async def search(self, incident: dict[str, Any], limit: int = 5) -> list[dict[str, Any]]:
        """
        Search ServiceNow KB and return ranked articles.

        We ask ServiceNow for more than the final limit because the first few raw
        candidates may be old/internal/unsafe. Ranking then picks the best ones.
        """

        query = self.build_query(incident)
        raw_articles = await self.sn.search_kb(
            query=query,
            category=incident.get("category"),
            limit=max(limit * 3, 10),
        )

        ranked = self.rank_articles(raw_articles, incident, query)
        return ranked[:limit]

    def rank_articles(
        self,
        articles: list[dict[str, Any]],
        incident: dict[str, Any],
        query: str,
    ) -> list[dict[str, Any]]:
        """
        Score articles using the masterplan scoring idea:

        - Keyword match
        - Category/subcategory match
        - Tags / metadata / customer-safe markers
        - Visibility
        - Published/active/freshness
        - Semantic-ish overlap using incident/query terms

        This intentionally allows your dev KB article to score high when:
        - short_description has VPN
        - text contains customer_visible self_service public
        - article is Published and active
        """

        query_terms = self._important_terms(query)
        incident_terms = self._incident_terms(incident)
        category_terms = self._category_terms(incident)

        ranked: list[dict[str, Any]] = []

        for article in articles:
            article_copy = dict(article)

            searchable_text = self._article_searchable_text(article)
            metadata_text = self._article_metadata_text(article)
            content_text = self._article_content_text(article)

            score = 0.0
            reasons: list[str] = []

            # 1. Keyword match: up to 0.30
            if query_terms:
                matched_terms = [term for term in query_terms if term in searchable_text]
                keyword_score = min(0.30, (len(matched_terms) / max(len(query_terms), 1)) * 0.30)

                if keyword_score:
                    score += keyword_score
                    reasons.append(f"keyword_match={matched_terms}:{keyword_score:.2f}")

            # 2. Strong title/description match: up to 0.10
            title_text = self._clean_text(
                " ".join(
                    str(article.get(key) or "")
                    for key in ("short_description", "title", "number")
                )
            )

            if any(term in title_text for term in query_terms):
                score += 0.10
                reasons.append("title_match:0.10")

            # 3. Category/subcategory/business context match: up to 0.10
            if category_terms:
                matched_category_terms = [
                    term for term in category_terms if term in searchable_text
                ]

                if matched_category_terms:
                    score += 0.10
                    reasons.append(f"category_context_match={matched_category_terms}:0.10")

            # 4. Customer-safe markers / tags / custom fields: up to 0.30
            safe_marker_score = self._customer_safe_marker_score(article, metadata_text, content_text)

            if safe_marker_score:
                score += safe_marker_score
                reasons.append(f"customer_safe_markers:{safe_marker_score:.2f}")

            # 5. Internal/restricted markers reduce score.
            if any(marker in metadata_text for marker in self.INTERNAL_MARKERS):
                score -= 0.20
                reasons.append("internal_or_restricted_marker:-0.20")

            # 6. Published + active: up to 0.10
            if self._is_published(article):
                score += 0.05
                reasons.append("published:0.05")

            if self._is_active(article):
                score += 0.05
                reasons.append("active:0.05")

            # 7. Freshness: up to 0.05
            if article.get("valid_to") or article.get("sys_updated_on"):
                score += 0.05
                reasons.append("freshness:0.05")

            # 8. Semantic-ish overlap using incident/query words: up to 0.10
            all_context_terms = query_terms | incident_terms
            if all_context_terms:
                matched_context_terms = [
                    term for term in all_context_terms if term in searchable_text
                ]

                semantic_score = min(
                    0.10,
                    (len(matched_context_terms) / max(len(all_context_terms), 1)) * 0.10,
                )

                if semantic_score:
                    score += semantic_score
                    reasons.append(f"semantic_overlap={matched_context_terms}:{semantic_score:.2f}")

            # 9. Optional custom confidence boost from ServiceNow.
            custom_boost = self._safe_float(article.get("u_cowork_confidence_boost"))

            if custom_boost:
                custom_boost = max(0.0, min(custom_boost, 0.15))
                score += custom_boost
                reasons.append(f"custom_boost:{custom_boost:.2f}")

            final_score = round(max(0.0, min(score, 0.99)), 2)

            article_copy["score"] = final_score
            article_copy["score_reasons"] = reasons
            article_copy["search_query"] = query
            article_copy["matched_query_terms"] = sorted(
                [term for term in query_terms if term in searchable_text]
            )

            ranked.append(article_copy)

        return sorted(ranked, key=lambda item: item.get("score") or 0.0, reverse=True)

    def _important_terms(self, text: str) -> set[str]:
        tokens = re.findall(r"[A-Za-z0-9]+", (text or "").lower())

        terms = {
            token
            for token in tokens
            if len(token) >= 3 and token not in self.STOP_WORDS
        }

        # Preserve important short IT terms.
        if re.search(r"\bip\b", (text or "").lower()):
            terms.add("ip")

        return terms

    def _incident_terms(self, incident: dict[str, Any]) -> set[str]:
        text = " ".join(
            str(incident.get(key) or "")
            for key in (
                "short_description",
                "description",
                "category",
                "subcategory",
                "cmdb_ci",
                "business_service",
                "assignment_group",
            )
        )

        return self._important_terms(text)

    def _category_terms(self, incident: dict[str, Any]) -> set[str]:
        text = " ".join(
            str(incident.get(key) or "")
            for key in ("category", "subcategory", "cmdb_ci", "business_service", "assignment_group")
        )

        return self._important_terms(text)

    def _article_searchable_text(self, article: dict[str, Any]) -> str:
        text_parts = [
            self._field_text(article, "number"),
            self._field_text(article, "short_description"),
            self._field_text(article, "title"),
            self._field_text(article, "text"),
            self._field_text(article, "content"),
            self._field_text(article, "description"),
            self._field_text(article, "tags"),
            self._field_text(article, "meta"),
            self._field_text(article, "topic"),
            self._field_text(article, "roles"),
            self._field_text(article, "kb_category"),
            self._field_text(article, "kb_category_display"),
            self._field_text(article, "u_cowork_visibility"),
        ]

        return self._clean_text(" ".join(text_parts))

    def _article_metadata_text(self, article: dict[str, Any]) -> str:
        text_parts = [
            self._field_text(article, "visibility"),
            self._field_text(article, "roles"),
            self._field_text(article, "tags"),
            self._field_text(article, "meta"),
            self._field_text(article, "topic"),
            self._field_text(article, "kb_category"),
            self._field_text(article, "kb_category_display"),
            self._field_text(article, "u_cowork_visibility"),
            self._field_text(article, "u_cowork_automation_allowed"),
            self._field_text(article, "u_cowork_safe_for_customer"),
        ]

        return self._clean_text(" ".join(text_parts))

    def _article_content_text(self, article: dict[str, Any]) -> str:
        text_parts = [
            self._field_text(article, "text"),
            self._field_text(article, "content"),
            self._field_text(article, "description"),
        ]

        return self._clean_text(" ".join(text_parts))

    def _field_text(self, article: dict[str, Any], key: str) -> str:
        value = article.get(key)

        if value is None:
            return ""

        if isinstance(value, dict):
            return " ".join(
                str(value.get(inner_key) or "")
                for inner_key in ("display_value", "value", "name", "label")
            )

        if isinstance(value, list):
            return " ".join(str(item) for item in value)

        return str(value)

    def _clean_text(self, text: str) -> str:
        text = html.unescape(text or "")
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"[_\-]+", "_", text)
        text = re.sub(r"\s+", " ", text)
        return text.lower().strip()

    def _customer_safe_marker_score(
        self,
        article: dict[str, Any],
        metadata_text: str,
        content_text: str,
    ) -> float:
        score = 0.0

        # Production-grade explicit fields.
        if self._truthy(article.get("u_cowork_safe_for_customer")):
            score += 0.15

        if self._truthy(article.get("u_cowork_automation_allowed")):
            score += 0.10

        if str(article.get("u_cowork_visibility") or "").lower().strip() in {
            "customer_safe",
            "customer_visible",
            "public",
            "self_service",
        }:
            score += 0.15

        # Metadata markers.
        metadata_marker_count = sum(
            1 for marker in self.CUSTOMER_SAFE_MARKERS if marker in metadata_text
        )

        if metadata_marker_count:
            score += min(0.20, metadata_marker_count * 0.07)

        # Dev/demo fallback: markers in the KB body.
        # This is what your current KB article has:
        # "customer_visible self_service public" inside article text.
        body_has_all_demo_markers = all(
            marker in content_text for marker in ("customer_visible", "self_service", "public")
        )

        if body_has_all_demo_markers:
            score += 0.30

        elif any(marker in content_text for marker in self.CUSTOMER_SAFE_MARKERS):
            score += 0.15

        return min(score, 0.30)

    def _is_published(self, article: dict[str, Any]) -> bool:
        state = str(article.get("workflow_state") or article.get("state") or "").lower().strip()
        return state in {"published", "publish", "active"}

    def _is_active(self, article: dict[str, Any]) -> bool:
        value = article.get("active")

        if value is None:
            # If ServiceNow does not return active, do not penalize.
            return True

        return self._truthy(value)

    def _truthy(self, value: Any) -> bool:
        if isinstance(value, bool):
            return value

        return str(value or "").lower().strip() in {"true", "1", "yes", "y"}

    def _safe_float(self, value: Any) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0