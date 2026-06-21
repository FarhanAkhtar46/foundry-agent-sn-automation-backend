from __future__ import annotations

import html
import re
from typing import Any

from pydantic import BaseModel

from app.config import settings


class KBClassification(BaseModel):
    metadata_classification: str
    content_classification: str
    final_classification: str
    reason: str
    confidence: float = 0.0


class KBClassifier:
    """
    Classify KB article safety.

    Output:
    - customer_safe
    - internal_only
    - unsafe
    - unclear

    Important for your current ServiceNow dev article:
    - meta is empty
    - topic is General
    - customer_visible self_service public exists inside article text
    So this classifier treats those body markers as customer_safe for dev/demo.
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

    INTERNAL_METADATA_MARKERS = {
        "internal_only",
        "agent_only",
        "admin_steps",
        "internal",
        "support_only",
    }

    UNSAFE_METADATA_MARKERS = {
        "restricted",
        "unsafe",
        "secret",
        "credential",
        "confidential",
    }

    INTERNAL_PATTERNS = [
        r"\badmin portal\b",
        r"\binternal url\b",
        r"\binternal link\b",
        r"\binternal only\b",
        r"\bagent only\b",
        r"\bsupport only\b",
        r"\bservice desk only\b",
        r"\bresolver only\b",
        r"\bpowershell\b",
        r"\bgraph explorer\b",
        r"\bdatabase query\b",
        r"\brole assignment\b",
        r"\bpermission change\b",
        r"\bunlock user in admin center\b",
        r"\breset mfa\b",
        r"\bsecurity logs?\b",
        r"\bbackend logs?\b",
        r"\bservice account\b",
        r"\badmin center\b",
        r"\bexchange admin\b",
        r"\bentra admin\b",
        r"\bazure portal\b",
        r"\bdirectory permissions?\b",
        r"\bmailbox permissions?\b",
        r"\bownership validation\b",
        r"\bowner validation\b",
        r"\brequires admin approval\b",
        r"\bprivileged access\b",
        r"\bescalate if\b",
        r"\bsupport steps?\b",
        r"\badmin action\b",
    ]

    UNSAFE_PATTERNS = [
        r"password\s*[:=]",
        r"secret\s*[:=]",
        r"token\s*[:=]",
        r"client_secret",
        r"access_token",
        r"refresh_token",
        r"api[_\-\s]?key\s*[:=]",
        r"credential\s*[:=]",
        r"\bshared secret\b",
    ]

    def classify(self, article: dict[str, Any], score: float | None = None) -> KBClassification:
        metadata = self.classify_metadata(article)
        content = self.classify_content(
            self._field_text(article, ("text", "content", "description"))
        )
        final = self.final_decision(metadata, content)

        confidence = float(score if score is not None else article.get("score") or 0.0)

        return KBClassification(
            metadata_classification=metadata,
            content_classification=content,
            final_classification=final,
            reason=f"metadata={metadata}; content={content}",
            confidence=confidence,
        )

    def classify_metadata(self, article: dict[str, Any]) -> str:
        state = str(article.get("workflow_state") or article.get("state") or "").lower().strip()

        if state and state not in {"published", "publish", "active"}:
            return "unsafe"

        active = article.get("active")

        if active is not None and not self._truthy(active):
            return "unsafe"

        metadata_text = self._metadata_text(article)
        content_text = self._content_text(article)

        # Explicit custom production fields.
        if self._truthy(article.get("u_cowork_safe_for_customer")):
            return "customer_safe"

        if str(article.get("u_cowork_visibility") or "").lower().strip() in {
            "customer_safe",
            "customer_visible",
            "public",
            "self_service",
        }:
            return "customer_safe"

        if str(article.get("u_cowork_visibility") or "").lower().strip() in {
            "internal_only",
            "agent_only",
            "admin_steps",
            "internal",
        }:
            return "internal_only"

        if str(article.get("u_cowork_visibility") or "").lower().strip() in {
            "unsafe",
            "restricted",
        }:
            return "unsafe"

        # Metadata field markers.
        if any(marker in metadata_text for marker in self.UNSAFE_METADATA_MARKERS):
            return "unsafe"

        if any(marker in metadata_text for marker in self.INTERNAL_METADATA_MARKERS):
            return "internal_only"

        if any(marker in metadata_text for marker in self.CUSTOMER_SAFE_MARKERS):
            return "customer_safe"

        # Dev/demo fallback:
        # Your current KB has "customer_visible self_service public" in the article body.
        if all(marker in content_text for marker in ("customer_visible", "self_service", "public")):
            return "customer_safe"

        return "unclear"

    def classify_content(self, content: str) -> str:
        clean_content = self._clean_text(content)

        if any(re.search(pattern, clean_content) for pattern in self.UNSAFE_PATTERNS):
            return "unsafe"

        if any(re.search(pattern, clean_content) for pattern in self.INTERNAL_PATTERNS):
            return "internal_only"

        return "customer_safe"

    @staticmethod
    def final_decision(metadata: str, content: str) -> str:
        if "unsafe" in {metadata, content}:
            return "unsafe"

        if "internal_only" in {metadata, content}:
            return "internal_only"

        if metadata == "customer_safe" and content == "customer_safe":
            return "customer_safe"

        return "unclear"

    def decision_for_score(self, classification: KBClassification, score: float) -> str:
        customer_safe_threshold = getattr(settings, "AUTOMATION_KB_CUSTOMER_SAFE_THRESHOLD", 0.85)
        internal_note_threshold = getattr(settings, "AUTOMATION_KB_INTERNAL_NOTE_THRESHOLD", 0.65)

        if (
            classification.final_classification == "customer_safe"
            and score >= customer_safe_threshold
        ):
            return "customer_comment"

        if (
            classification.final_classification == "internal_only"
            or score >= internal_note_threshold
        ):
            return "internal_work_note"

        return "human_handoff"

    def build_customer_summary(self, article: dict[str, Any], incident: dict[str, Any]) -> str:
        title = (
            article.get("short_description")
            or article.get("title")
            or article.get("number")
            or "the recommended knowledge article"
        )

        raw_text = self._field_text(article, ("text", "content", "description"))
        clean_text = self._clean_for_customer(raw_text)

        steps = self._extract_customer_steps(clean_text)

        caller_name = (
            incident.get("caller_display")
            or incident.get("caller_name")
            or "there"
        )

        lines = [
            f"Hi {caller_name},",
            "",
            f"I found a recommended troubleshooting guide for this issue: {title}.",
            "Please try these steps:",
        ]

        for index, step in enumerate(steps, start=1):
            lines.append(f"{index}. {step[:250]}")

        lines.extend(
            [
                "",
                "If the issue continues, please reply to this ticket with the exact error message or a screenshot.",
            ]
        )

        return "\n".join(lines)

    def build_internal_note(
        self,
        article: dict[str, Any],
        classification: KBClassification,
        score: float,
        correlation_id: str,
    ) -> str:
        score_reasons = article.get("score_reasons") or []

        if isinstance(score_reasons, list):
            score_reasons_text = "\n".join(f"- {reason}" for reason in score_reasons)
        else:
            score_reasons_text = str(score_reasons)

        return (
            "Microsoft Copilot Cowork KB decision.\n"
            f"KB: {article.get('number') or article.get('kb_number') or 'unknown'} - "
            f"{article.get('short_description') or article.get('title') or 'unknown'}\n"
            f"Metadata classification: {classification.metadata_classification}\n"
            f"Content classification: {classification.content_classification}\n"
            f"Final classification: {classification.final_classification}\n"
            f"Confidence score: {score:.2f}\n"
            f"Reason: {classification.reason}\n"
            f"Score reasons:\n{score_reasons_text or '- none'}\n"
            f"Correlation ID: {correlation_id}"
        )


    def to_agent_card(
        self,
        article: dict[str, Any],
        classification: KBClassification | None = None,
    ) -> dict[str, Any]:
        """
        Convert a ServiceNow KB article into the stable card shape consumed by the
        hosted agent. The hosted agent should reason over these normalized fields
        instead of raw article HTML.
        """
        score = float(article.get("score") or 0.0)
        classification = classification or self.classify(article, score=score)
        final_classification = classification.final_classification
        contains_internal_steps = final_classification in {"internal_only", "unsafe"}
        contains_secret_like_content = final_classification == "unsafe"
        recommended_use = self._recommended_use(classification, score)
        clean_text = self._clean_for_customer(
            self._field_text(article, ("text", "content", "description"))
        )
        customer_steps = self._extract_customer_steps(clean_text)
        internal_steps = self._extract_support_steps(clean_text)
        article_number = article.get("number") or article.get("kb_number")
        title = article.get("short_description") or article.get("title") or "Knowledge article"

        return {
            "sysId": article.get("sys_id"),
            "articleNumber": article_number,
            "title": title,
            "visibility": article.get("u_cowork_visibility")
            or article.get("roles")
            or "unknown",
            "confidence": score,
            "metadataClassification": classification.metadata_classification,
            "contentClassification": classification.content_classification,
            "finalClassification": final_classification,
            "containsInternalSteps": contains_internal_steps,
            "containsSecretLikeContent": contains_secret_like_content,
            "recommendedUse": recommended_use,
            "reason": classification.reason,
            "scoreReasons": article.get("score_reasons") or [],
            "safeCustomerContent": "\n".join(customer_steps[:5]) if recommended_use == "customer_response" else "",
            "safeCustomerMessage": self._safe_handoff_customer_message(article),
            "customerSafeSummary": self._customer_safe_summary(title, customer_steps),
            "internalSupportSummary": self._internal_support_summary(article),
            "internalSupportSteps": internal_steps[:10],
        }

    def _recommended_use(self, classification: KBClassification, score: float) -> str:
        if (
            classification.final_classification == "customer_safe"
            and score >= getattr(settings, "AUTOMATION_KB_CUSTOMER_SAFE_THRESHOLD", 0.85)
        ):
            return "customer_response"

        if classification.final_classification in {"internal_only", "unsafe"}:
            return "support_handoff"

        if score >= getattr(settings, "AUTOMATION_KB_INTERNAL_NOTE_THRESHOLD", 0.65):
            return "human_review"

        return "human_review"

    def _customer_safe_summary(self, title: str, steps: list[str]) -> str:
        if steps:
            return f"Customer-safe troubleshooting guidance available for: {title}."
        return f"Customer-safe article candidate found: {title}."

    def _internal_support_summary(self, article: dict[str, Any]) -> str:
        title = article.get("short_description") or article.get("title") or "matched KB"
        number = article.get("number") or article.get("kb_number") or "unknown"
        return (
            f"Support should review {number} - {title}. "
            "Use the matched KB to decide whether the requester can self-serve or needs admin/support action."
        )

    def _safe_handoff_customer_message(self, article: dict[str, Any]) -> str:
        title = (article.get("short_description") or article.get("title") or "").lower()

        if "distribution list" in title or re.search(r"\bdl\b", title):
            issue_text = "distribution list settings may require support validation"
        else:
            issue_text = "this request requires support team review"

        return (
            "Hi there,\n\n"
            f"This issue requires support team action because {issue_text}.\n\n"
            "A support person will review your request and assist you shortly. "
            "Please keep this ticket updated if you receive any specific error message or screenshot."
        )

    def _extract_support_steps(self, clean_text: str) -> list[str]:
        if not clean_text:
            return []

        excluded_markers = {
            "customer_visible",
            "self_service",
            "self-service",
            "public",
            "internal_only",
            "agent_only",
            "admin_steps",
            "support_only",
        }

        lines = [line.strip() for line in clean_text.splitlines() if line.strip()]
        steps: list[str] = []

        for line in lines:
            lower = line.lower().strip()

            if lower in excluded_markers:
                continue

            if all(marker in lower for marker in ("customer_visible", "self_service", "public")):
                continue

            cleaned = re.sub(r"^\s*\d+[\.)]\s*", "", line).strip()
            cleaned = re.sub(r"^\s*[-*•]\s*", "", cleaned).strip()

            if len(cleaned) < 8:
                continue

            if cleaned not in steps:
                steps.append(cleaned)

            if len(steps) >= 10:
                break

        return steps

    def _metadata_text(self, article: dict[str, Any]) -> str:
        return self._clean_text(
            self._field_text(
                article,
                (
                    "visibility",
                    "roles",
                    "tags",
                    "meta",
                    "topic",
                    "kb_category",
                    "kb_category_display",
                    "u_cowork_visibility",
                    "u_cowork_automation_allowed",
                    "u_cowork_safe_for_customer",
                ),
            )
        )

    def _content_text(self, article: dict[str, Any]) -> str:
        return self._clean_text(
            self._field_text(article, ("text", "content", "description"))
        )

    def _field_text(self, article: dict[str, Any], keys: tuple[str, ...] | list[str] | str) -> str:
        if isinstance(keys, str):
            keys = (keys,)

        values: list[str] = []

        for key in keys:
            value = article.get(key)

            if value is None:
                continue

            if isinstance(value, dict):
                values.append(
                    " ".join(
                        str(value.get(inner_key) or "")
                        for inner_key in ("display_value", "value", "name", "label")
                    )
                )
            elif isinstance(value, list):
                values.append(" ".join(str(item) for item in value))
            else:
                values.append(str(value))

        return " ".join(values)

    def _clean_text(self, text: str) -> str:
        text = html.unescape(text or "")
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text)
        return text.lower().strip()

    def _clean_for_customer(self, text: str) -> str:
        text = html.unescape(text or "")
        text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"</p>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\r", "\n", text)
        text = re.sub(r"\n+", "\n", text)
        text = re.sub(r"[ \t]+", " ", text)

        # Remove explicit metadata marker line from customer comment.
        text = re.sub(
            r"\bcustomer_visible\b\s+\bself_service\b\s+\bpublic\b",
            "",
            text,
            flags=re.IGNORECASE,
        )

        return text.strip()

    def _extract_customer_steps(self, clean_text: str) -> list[str]:
        lines = [line.strip(" -•\t") for line in clean_text.splitlines() if line.strip()]

        steps: list[str] = []

        for line in lines:
            normalized = line.strip()

            if not normalized:
                continue

            lower = normalized.lower()

            if lower in {
                "customer_visible",
                "self_service",
                "public",
            }:
                continue

            if all(marker in lower for marker in ("customer_visible", "self_service", "public")):
                continue

            # Strip leading numeric bullets like "1. Restart VPN".
            normalized = re.sub(r"^\d+[\.\)]\s*", "", normalized).strip()

            if len(normalized) < 8:
                continue

            if normalized not in steps:
                steps.append(normalized)

            if len(steps) >= 5:
                break

        if not steps:
            sentences = [
                sentence.strip()
                for sentence in re.split(r"[\.;]+", clean_text)
                if len(sentence.strip()) >= 8
            ]

            steps = sentences[:5]

        return steps or ["Review the recommended troubleshooting steps in the linked knowledge article."]

    def _truthy(self, value: Any) -> bool:
        if isinstance(value, bool):
            return value

        return str(value or "").lower().strip() in {"true", "1", "yes", "y"}