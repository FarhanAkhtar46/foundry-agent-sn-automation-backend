from __future__ import annotations

import re
from typing import Any

from app.config import settings
from app.db.repository import Repository
from app.services.audit_service import AuditService
from app.services.graph_client import GraphClient
from app.services.intent_classifier import IntentClassifier
from app.services.kb_classifier import KBClassifier
from app.services.kb_search_service import KBSearchService
from app.services.password_reset_service import PasswordResetService
from app.services.policy_engine import PolicyEngine
from app.services.profile_update_service import ProfileUpdateService
from app.services.servicenow_client import ServiceNowClient
from app.utils.correlation import new_correlation_id


class IncidentProcessor:
    def __init__(
        self,
        repo: Repository,
        servicenow_client: ServiceNowClient,
        graph_client: GraphClient,
    ) -> None:
        self.repo = repo
        self.sn = servicenow_client
        self.graph = graph_client
        self.intent = IntentClassifier()
        self.policy = PolicyEngine()
        self.audit = AuditService(repo)
        self.kb_search = KBSearchService(servicenow_client)
        self.kb_classifier = KBClassifier()

    async def analyze_incident(
        self,
        incident_sys_id: str,
        authenticated_user_upn: str | None = None,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        correlation_id = correlation_id or new_correlation_id()

        incident = await self.sn.get_incident(incident_sys_id)
        caller = await self._get_caller(incident)

        intent = self.intent.classify(incident)
        action = self._action_from_intent(intent.name)

        policy = self.policy.evaluate(
            incident,
            caller=caller,
            action=action,
            authenticated_user_upn=authenticated_user_upn,
            strict_identity=action in {"password_reset", "profile_update"},
        )

        return {
            "incident_sys_id": incident_sys_id,
            "incident_number": incident.get("number"),
            "detected_intent": intent.name,
            "confidence": intent.confidence,
            "policy_allowed": policy.allowed,
            "recommended_action": "run_incident_automation"
            if policy.allowed
            else "human_handoff",
            "reason": policy.reason,
            "correlation_id": correlation_id,
        }

    async def run_incident_automation(
        self,
        incident_sys_id: str,
        authenticated_user_upn: str | None = None,
        job_id: str | None = None,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        correlation_id = correlation_id or new_correlation_id()

        job = (
            await self.repo.get_job(job_id)
            if job_id
            else await self.repo.find_active_job_by_incident(incident_sys_id)
        )

        if not job:
            job = await self.repo.create_job(
                incident_sys_id,
                source="cowork_api",
                correlation_id=correlation_id,
                status="processing",
            )
        else:
            await self.repo.update_job_status(job.id, "processing")

        incident = await self.sn.get_incident(incident_sys_id)
        caller = await self._get_caller(incident)

        intent = self.intent.classify(incident)

        await self.repo.update_job_intent(job.id, intent.name)

        await self.audit.write_event(
            job.id,
            incident_sys_id,
            "incident_processor",
            "intent_classified",
            intent.name,
            "success",
            correlation_id,
            details=intent.model_dump(),
        )

        action = self._action_from_intent(intent.name)

        policy = self.policy.evaluate(
            incident,
            caller=caller,
            action=action,
            authenticated_user_upn=authenticated_user_upn,
            strict_identity=intent.name in {"password_reset", "profile_update"},
        )

        await self.repo.create_policy_decision(
            job_id=job.id,
            incident_sys_id=incident_sys_id,
            policy_name=policy.policy_name,
            passed=policy.allowed,
            reason=policy.reason,
        )

        if not policy.allowed:
            await self.sn.add_work_note(
                incident_sys_id,
                (
                    "Microsoft Copilot Cowork skipped automation. "
                    f"Reason: {policy.reason}. "
                    f"Correlation ID: {correlation_id}"
                ),
            )

            await self.sn.update_cowork_tracking(
                incident_sys_id,
                processed=True,
                job_id=job.id,
                correlation_id=correlation_id,
                decision="policy_denied",
                last_status="human_handoff",
                authenticated_user_upn=authenticated_user_upn,
            )

            await self.repo.update_job_status(
                job.id,
                "escalated",
                failure_reason=policy.reason,
            )

            await self.audit.write_event(
                job.id,
                incident_sys_id,
                "incident_processor",
                "policy_check",
                "deny",
                policy.reason,
                correlation_id,
                policy_result=policy.model_dump(),
            )

            return self._safe_result(
                job.id,
                incident,
                "escalated",
                "human_handoff",
                correlation_id,
                reason=policy.reason,
                work_note=True,
            )

        if intent.name == "password_reset":
            result = await PasswordResetService(
                self.sn,
                self.graph,
                self.repo,
                self.audit,
            ).handle_password_reset(
                job.id,
                incident,
                caller,
                correlation_id,
                authenticated_user_upn,
            )

            return self._safe_result(
                job.id,
                incident,
                result.get("status"),
                "password_reset",
                correlation_id,
                result.get("reason"),
                customer=result.get("status") == "completed",
                work_note=True,
                final_state=result.get("final_state"),
            )

        if intent.name == "profile_update":
            result = await ProfileUpdateService(
                self.sn,
                self.graph,
                self.repo,
                self.audit,
            ).handle_profile_update(
                job.id,
                incident,
                caller,
                correlation_id,
                authenticated_user_upn,
            )

            return self._safe_result(
                job.id,
                incident,
                result.get("status"),
                "profile_update",
                correlation_id,
                result.get("reason"),
                customer=result.get("status") == "completed",
                work_note=True,
                final_state=result.get("final_state"),
            )

        return await self._handle_kb_flow(
            job_id=job.id,
            incident=incident,
            correlation_id=correlation_id,
            authenticated_user_upn=authenticated_user_upn,
        )

    async def _handle_kb_flow(
        self,
        job_id: str,
        incident: dict[str, Any],
        correlation_id: str,
        authenticated_user_upn: str | None = None,
    ) -> dict[str, Any]:
        incident_id = incident.get("sys_id")

        candidates = await self.kb_search.search(incident)

        if not candidates:
            reason = "no_kb_match"

            await self.sn.add_work_note(
                incident_id,
                (
                    "Microsoft Copilot Cowork did not find a confident KB match. "
                    f"Correlation ID: {correlation_id}"
                ),
            )

            await self.sn.update_cowork_tracking(
                incident_id,
                processed=True,
                job_id=job_id,
                correlation_id=correlation_id,
                decision="no_confident_kb_match",
                last_status="human_handoff",
                authenticated_user_upn=authenticated_user_upn,
            )

            await self.repo.update_job_status(
                job_id,
                "escalated",
                failure_reason=reason,
            )

            await self.audit.write_event(
                job_id,
                incident_id,
                "incident_processor",
                "kb_search",
                "handoff",
                reason,
                correlation_id,
            )

            return self._safe_result(
                job_id,
                incident,
                "escalated",
                "human_handoff",
                correlation_id,
                reason=reason,
                work_note=True,
            )

        best = candidates[0]
        score = float(best.get("score") or 0.0)

        classification = self.kb_classifier.classify(best, score=score)
        decision = self.kb_classifier.decision_for_score(classification, score)

        await self.repo.create_kb_decision(
            job_id=job_id,
            incident_sys_id=incident_id,
            kb_sys_id=best.get("sys_id"),
            kb_number=best.get("number"),
            score=score,
            metadata_classification=classification.metadata_classification,
            content_classification=classification.content_classification,
            final_decision=decision,
            reason=classification.reason,
        )

        if decision == "customer_comment":
            comment = self.kb_classifier.build_customer_summary(best, incident)
            note = self.kb_classifier.build_internal_note(
                best,
                classification,
                score,
                correlation_id,
            )

            await self.sn.add_customer_comment(incident_id, comment)

            await self.sn.add_work_note(incident_id, note)

            await self.sn.move_to_awaiting_user(
                incident_id,
                "Customer-safe KB response provided by Microsoft Copilot Cowork.",
            )

            await self.repo.update_job_status(job_id, "awaiting_user")

            await self.sn.update_cowork_tracking(
                incident_id,
                processed=True,
                job_id=job_id,
                correlation_id=correlation_id,
                decision="kb_customer_comment",
                last_status="awaiting_user",
                authenticated_user_upn=authenticated_user_upn,
            )

            await self.audit.write_event(
                job_id,
                incident_id,
                "incident_processor",
                "kb_customer_response",
                "approve",
                "awaiting_user",
                correlation_id,
                details={
                    "kb": best.get("number"),
                    "score": score,
                    "classification": classification.model_dump(),
                },
            )

            return self._safe_result(
                job_id,
                incident,
                "awaiting_user",
                "kb_customer_response",
                correlation_id,
                customer=True,
                work_note=True,
                final_state=settings.SERVICENOW_STATE_AWAITING_USER,
            )

        note = self.kb_classifier.build_internal_note(
            best,
            classification,
            score,
            correlation_id,
        )

        await self.sn.add_work_note(incident_id, note)

        await self.repo.update_job_status(
            job_id,
            "escalated",
            failure_reason=decision,
        )

        await self.audit.write_event(
            job_id,
            incident_id,
            "incident_processor",
            "kb_internal_note",
            "handoff",
            decision,
            correlation_id,
            details={
                "kb": best.get("number"),
                "score": score,
                "classification": classification.model_dump(),
            },
        )

        await self.sn.update_cowork_tracking(
            incident_id,
            processed=True,
            job_id=job_id,
            correlation_id=correlation_id,
            decision="internal_kb_work_note",
            last_status="human_handoff",
            authenticated_user_upn=authenticated_user_upn,
        )

        return self._safe_result(
            job_id,
            incident,
            "escalated",
            "kb_internal_note",
            correlation_id,
            reason=decision,
            work_note=True,
        )

    async def process_user_comment(
        self,
        *,
        incident_sys_id: str,
        latest_comment: str,
        correlation_id: str,
        job_id: str | None = None,
        caller_display: str | None = None,
    ) -> dict[str, Any]:
        incident = await self.sn.get_incident(incident_sys_id)

        if self._is_resolution_confirmation(latest_comment):
            resolution_code = getattr(
                settings,
                "SERVICENOW_RESOLUTION_CODE_KB_SELF_SERVICE",
                "Solved (Permanently)",
            )

            close_notes = (
                "Requester confirmed that the issue is fixed after following "
                "the Microsoft Copilot Cowork KB troubleshooting steps."
            )

            await self.sn.add_work_note(
                incident_sys_id,
                (
                    "Microsoft Copilot Cowork detected requester confirmation "
                    "that the issue is fixed.\n"
                    "Action: Resolving incident.\n"
                    f"Latest requester comment: {latest_comment[:500]}\n"
                    f"Correlation ID: {correlation_id}"
                ),
            )

            await self.sn.resolve_incident(
                incident_sys_id,
                resolution_code,
                close_notes,
            )

            await self.sn.update_cowork_tracking(
                incident_sys_id,
                processed=True,
                job_id=job_id,
                correlation_id=correlation_id,
                decision="user_confirmed_resolved",
                last_status="resolved",
            )

            if job_id:
                await self.repo.update_job_status(job_id, "completed")

                await self.audit.write_event(
                    job_id,
                    incident_sys_id,
                    "incident_processor",
                    "user_comment_resolution",
                    "approve",
                    "resolved",
                    correlation_id,
                    details={
                        "latest_comment": latest_comment[:500],
                        "caller_display": caller_display,
                    },
                )

            return {
                "status": "resolved",
                "decision": "user_confirmed_resolved",
                "incident_sys_id": incident_sys_id,
                "incident_number": incident.get("number"),
                "correlation_id": correlation_id,
            }

        if self._is_not_resolved_comment(latest_comment):
            await self.sn.add_work_note(
                incident_sys_id,
                (
                    "Microsoft Copilot Cowork detected that the requester is "
                    "still facing the issue.\n"
                    "Action: Keeping incident open for human support review.\n"
                    f"Latest requester comment: {latest_comment[:500]}\n"
                    f"Correlation ID: {correlation_id}"
                ),
            )

            await self.sn.update_cowork_tracking(
                incident_sys_id,
                processed=True,
                job_id=job_id,
                correlation_id=correlation_id,
                decision="user_says_not_resolved",
                last_status="human_followup_required",
            )

            if job_id:
                await self.repo.update_job_status(
                    job_id,
                    "escalated",
                    failure_reason="user_says_not_resolved",
                )

                await self.audit.write_event(
                    job_id,
                    incident_sys_id,
                    "incident_processor",
                    "user_comment_followup",
                    "handoff",
                    "human_followup_required",
                    correlation_id,
                    details={
                        "latest_comment": latest_comment[:500],
                        "caller_display": caller_display,
                    },
                )

            return {
                "status": "human_followup_required",
                "decision": "user_says_not_resolved",
                "incident_sys_id": incident_sys_id,
                "incident_number": incident.get("number"),
                "correlation_id": correlation_id,
            }

        return {
            "status": "ignored",
            "decision": "comment_not_resolution_related",
            "incident_sys_id": incident_sys_id,
            "incident_number": incident.get("number"),
            "correlation_id": correlation_id,
        }

    def _is_resolution_confirmation(self, text: str) -> bool:
        text = (text or "").lower()

        negative_patterns = [
            r"\bnot\s+fixed\b",
            r"\bstill\s+not\s+working\b",
            r"\bnot\s+resolved\b",
            r"\bstill\s+same\b",
            r"\bdid\s+not\s+work\b",
            r"\bdoes\s+not\s+work\b",
            r"\bissue\s+continues\b",
            r"\bstill\s+facing\b",
        ]

        if any(re.search(pattern, text) for pattern in negative_patterns):
            return False

        positive_patterns = [
            r"\bissue\s+fixed\b",
            r"\bissue\s+is\s+fixed\b",
            r"\bfixed\b",
            r"\bresolved\b",
            r"\bsolve[d]?\b",
            r"\bworking\s+now\b",
            r"\bit\s+works\b",
            r"\bnow\s+working\b",
            r"\bproblem\s+solved\b",
            r"\bthanks.*fixed\b",
            r"\bthank you.*fixed\b",
        ]

        return any(re.search(pattern, text) for pattern in positive_patterns)

    def _is_not_resolved_comment(self, text: str) -> bool:
        text = (text or "").lower()

        negative_patterns = [
            r"\bnot\s+fixed\b",
            r"\bstill\s+not\s+working\b",
            r"\bnot\s+resolved\b",
            r"\bstill\s+same\b",
            r"\bdid\s+not\s+work\b",
            r"\bdoes\s+not\s+work\b",
            r"\bissue\s+continues\b",
            r"\bstill\s+facing\b",
        ]

        return any(re.search(pattern, text) for pattern in negative_patterns)    

    async def _get_caller(self, incident: dict[str, Any]) -> dict[str, Any]:
        if isinstance(incident.get("caller"), dict):
            return incident["caller"]

        caller = incident.get("caller_id")

        if isinstance(caller, dict):
            caller_id = caller.get("value")
        else:
            caller_id = caller

        if caller_id:
            try:
                return await self.sn.get_user(str(caller_id))
            except Exception:
                pass

        return {
            "email": incident.get("caller_email")
            or incident.get("u_authenticated_user_upn"),
            "name": incident.get("caller_display"),
        }

    def _is_resolution_confirmation(self, text: str) -> bool:
        text = (text or "").lower()

        negative_patterns = [
            r"\bnot\s+fixed\b",
            r"\bstill\s+not\s+working\b",
            r"\bnot\s+resolved\b",
            r"\bstill\s+same\b",
            r"\bdid\s+not\s+work\b",
            r"\bdoes\s+not\s+work\b",
            r"\bissue\s+continues\b",
            r"\bstill\s+facing\b",
        ]

        if any(re.search(pattern, text) for pattern in negative_patterns):
            return False

        positive_patterns = [
            r"\bissue\s+fixed\b",
            r"\bissue\s+is\s+fixed\b",
            r"\bfixed\b",
            r"\bresolved\b",
            r"\bsolve[d]?\b",
            r"\bworking\s+now\b",
            r"\bit\s+works\b",
            r"\bnow\s+working\b",
            r"\bproblem\s+solved\b",
            r"\bthanks.*fixed\b",
            r"\bthank you.*fixed\b",
        ]

        return any(re.search(pattern, text) for pattern in positive_patterns)

    def _is_not_resolved_comment(self, text: str) -> bool:
        text = (text or "").lower()

        negative_patterns = [
            r"\bnot\s+fixed\b",
            r"\bstill\s+not\s+working\b",
            r"\bnot\s+resolved\b",
            r"\bstill\s+same\b",
            r"\bdid\s+not\s+work\b",
            r"\bdoes\s+not\s+work\b",
            r"\bissue\s+continues\b",
            r"\bstill\s+facing\b",
        ]

        return any(re.search(pattern, text) for pattern in negative_patterns)

    @staticmethod
    def _action_from_intent(intent_name: str) -> str:
        return {
            "password_reset": "password_reset",
            "profile_update": "profile_update",
        }.get(intent_name, "kb_self_service")

    @staticmethod
    def _safe_result(
        job_id: str,
        incident: dict[str, Any],
        status: str,
        decision: str,
        correlation_id: str,
        reason: str | None = None,
        customer: bool = False,
        work_note: bool = False,
        final_state: str | None = None,
    ) -> dict[str, Any]:
        return {
            "incident_sys_id": incident.get("sys_id"),
            "incident_number": incident.get("number"),
            "job_id": job_id,
            "status": status,
            "decision": decision,
            "customer_comment_added": customer,
            "internal_work_note_added": work_note,
            "final_state": final_state,
            "correlation_id": correlation_id,
            "reason": reason,
        }