from __future__ import annotations

import html
import re
from typing import Any

from app.config import settings
from app.db.repository import Repository
from app.schemas.foundry_agent import AgentDecision, AgentProcessResult
from app.services.agent_context_builder import AgentContextBuilder
from app.services.audit_service import AuditService
from app.services.exceptions import ExternalServiceDisabledError, ExternalServiceError
from app.services.foundry_agent_client import FoundryAgentClient
from app.services.graph_client import GraphClient
from app.services.kb_classifier import KBClassifier
from app.services.password_reset_service import PasswordResetService
from app.services.policy_engine import PolicyEngine, PolicyResult
from app.services.profile_update_service import ProfileUpdateService
from app.services.servicenow_client import ServiceNowClient
from app.utils.correlation import new_correlation_id
from app.utils.sanitization import sanitize_error


class AgentOrchestrationService:
    """
    Backend orchestration layer for Azure AI Foundry Agent.

    Important responsibility split:
    - Foundry Agent decides the safest next action.
    - Backend policy is the final authority.
    - Backend performs ServiceNow / Microsoft Graph actions.
    - Backend formats final customer comments and internal work notes.

    For internal KB:
    - Do not expose admin/support-only KB content to the requester.
    - Add a safe customer-visible comment.
    - Add a detailed internal work note for the support person.
    """

    AUTOMATION_ACTIONS = {
        "reset_password",
        "update_profile",
        "add_customer_kb_comment",
    }

    SAFE_NON_AUTOMATION_ACTIONS = {
        "handoff_to_human",
        "add_internal_work_note",
        "no_action",
    }

    def __init__(
        self,
        repo: Repository,
        servicenow_client: ServiceNowClient,
        graph_client: GraphClient,
        foundry_agent_client: FoundryAgentClient,
    ) -> None:
        self.repo = repo
        self.sn = servicenow_client
        self.graph = graph_client
        self.foundry = foundry_agent_client
        self.audit = AuditService(repo)
        self.policy = PolicyEngine()
        self.kb_classifier = KBClassifier()
        self.context_builder = AgentContextBuilder(servicenow_client, graph_client)

    async def build_context(
        self,
        *,
        incident_sys_id: str,
        job_id: str | None,
        correlation_id: str | None,
        authenticated_user_upn: str | None = None,
    ) -> dict[str, Any]:
        return await self.context_builder.build(
            incident_sys_id=incident_sys_id,
            job_id=job_id,
            correlation_id=correlation_id or new_correlation_id(),
            authenticated_user_upn=authenticated_user_upn,
        )

    async def process_job(
        self,
        *,
        incident_sys_id: str,
        job_id: str | None = None,
        correlation_id: str | None = None,
        authenticated_user_upn: str | None = None,
    ) -> AgentProcessResult:
        correlation_id = correlation_id or new_correlation_id()

        job = await self._ensure_job(
            incident_sys_id=incident_sys_id,
            job_id=job_id,
            correlation_id=correlation_id,
        )

        context = await self.build_context(
            incident_sys_id=incident_sys_id,
            job_id=str(job.id),
            correlation_id=correlation_id,
            authenticated_user_upn=authenticated_user_upn,
        )

        try:
            agent_response = await self.foundry.invoke(context)
        except Exception as exc:
            reason = f"foundry_agent_invocation_failed: {sanitize_error(exc)}"

            await self.sn.add_work_note(
                incident_sys_id,
                (
                    "Azure AI Foundry Agent invocation failed.\n"
                    "Action: human support review required.\n"
                    f"Correlation ID: {correlation_id}"
                ),
            )

            await self.repo.update_job_status(
                str(job.id),
                "failed",
                failure_reason="foundry_agent_invocation_failed",
            )

            await self.audit.write_event(
                str(job.id),
                incident_sys_id,
                "foundry_agent",
                "invoke",
                "error",
                "failed",
                correlation_id,
                details={"error": reason},
            )

            return AgentProcessResult(
                status="failed",
                decision="foundry_agent_invocation_failed",
                incident_sys_id=incident_sys_id,
                incident_number=context.get("incident", {}).get("number"),
                job_id=str(job.id),
                correlation_id=correlation_id,
                reason=reason,
                internal_work_note_added=True,
                policy_allowed=False,
            )

        if not agent_response.success or not agent_response.decision:
            reason = agent_response.error or "foundry_agent_returned_no_decision"

            await self.sn.add_work_note(
                incident_sys_id,
                (
                    "Azure AI Foundry Agent did not return a valid automation decision.\n"
                    f"Reason: {reason}\n"
                    "Action: human support review required.\n"
                    f"Correlation ID: {correlation_id}"
                ),
            )

            await self.repo.update_job_status(
                str(job.id),
                "escalated",
                failure_reason=reason,
            )

            await self.audit.write_event(
                str(job.id),
                incident_sys_id,
                "foundry_agent",
                "decision",
                "handoff",
                reason,
                correlation_id,
                details={"agent_response": agent_response.model_dump()},
            )

            return AgentProcessResult(
                status="escalated",
                decision="human_handoff",
                incident_sys_id=incident_sys_id,
                incident_number=context.get("incident", {}).get("number"),
                job_id=str(job.id),
                correlation_id=correlation_id,
                reason=reason,
                internal_work_note_added=True,
                policy_allowed=False,
            )

        decision = agent_response.decision

        # If a relevant internal/support-only KB exists, convert policy-denied / handoff
        # into internal KB handoff instead of stopping with generic policy_denied.
        decision = self._promote_internal_kb_handoff_when_available(
            decision=decision,
            context=context,
        )

        # If backend policy blocks automation and no internal KB was selected,
        # force a safe human handoff.
        decision = self._force_handoff_for_backend_policy_block(
            decision=decision,
            context=context,
        )

        # Handles model mistakes like confidence 0.0 while all backend checks passed.
        decision = self._normalize_decision_confidence(
            decision=decision,
            context=context,
        )

        await self.repo.update_job_intent(str(job.id), decision.intent)

        await self.audit.write_event(
            str(job.id),
            incident_sys_id,
            "foundry_agent",
            "decision",
            decision.recommendedAction,
            "success",
            correlation_id,
            details=decision.model_dump(),
        )

        policy_result = await self.validate_decision_policy(
            incident_context=context,
            decision=decision,
            authenticated_user_upn=authenticated_user_upn,
        )

        await self.repo.create_policy_decision(
            job_id=str(job.id),
            incident_sys_id=incident_sys_id,
            policy_name=policy_result.policy_name,
            passed=policy_result.allowed,
            reason=policy_result.reason,
        )

        if not policy_result.allowed:
            internal_kb_decision = self._internal_kb_decision_if_available(
                context=context,
                original_decision=decision,
            )

            if internal_kb_decision:
                return await self._execute_internal_work_note(
                    job_id=str(job.id),
                    context=context,
                    decision=internal_kb_decision,
                    authenticated_user_upn=authenticated_user_upn,
                )

            if decision.recommendedAction == "handoff_to_human":
                return await self._execute_handoff(
                    job_id=str(job.id),
                    context=context,
                    decision=decision,
                    reason=decision.reason or policy_result.reason,
                    authenticated_user_upn=authenticated_user_upn,
                )

            if decision.recommendedAction == "add_internal_work_note":
                return await self._execute_internal_work_note(
                    job_id=str(job.id),
                    context=context,
                    decision=decision,
                    authenticated_user_upn=authenticated_user_upn,
                )

            return await self._handle_policy_denied(
                job_id=str(job.id),
                context=context,
                decision=decision,
                policy_result=policy_result,
                correlation_id=correlation_id,
                authenticated_user_upn=authenticated_user_upn,
            )

        return await self.execute_decision(
            job_id=str(job.id),
            incident_context=context,
            decision=decision,
            policy_result=policy_result,
            authenticated_user_upn=authenticated_user_upn,
        )

    async def validate_decision_policy(
        self,
        *,
        incident_context: dict[str, Any],
        decision: AgentDecision,
        authenticated_user_upn: str | None = None,
    ) -> PolicyResult:
        """
        Validate Foundry agent decision with backend policy.

        Category/subcategory allowlist should block sensitive automation,
        but it must not block safe internal KB handoff.
        """

        if decision.recommendedAction == "handoff_to_human":
            return PolicyResult(
                allowed=True,
                reason=decision.reason or "agent_recommended_human_handoff",
                failed_rules=[],
                recommended_group="human_support",
                risk_level="low",
            )

        if decision.recommendedAction == "add_internal_work_note":
            return PolicyResult(
                allowed=True,
                reason=decision.reason or "agent_recommended_internal_work_note",
                failed_rules=[],
                recommended_group="human_support",
                risk_level="low",
            )

        if decision.recommendedAction == "no_action":
            return PolicyResult(
                allowed=True,
                reason=decision.reason or "no_action_requested",
                failed_rules=[],
                risk_level="low",
            )

        policy_context = incident_context.get("policy", {})
        excluded_reason = policy_context.get("excludedReason")

        if excluded_reason:
            return PolicyResult(
                allowed=False,
                reason=str(excluded_reason),
                failed_rules=str(excluded_reason).split(","),
                recommended_group="human_support",
                risk_level="high",
            )

        if decision.recommendedAction in self.AUTOMATION_ACTIONS:
            if decision.confidence < settings.FOUNDRY_AGENT_MIN_CONFIDENCE:
                return PolicyResult(
                    allowed=False,
                    reason="foundry_agent_confidence_below_threshold",
                    failed_rules=["foundry_agent_confidence_below_threshold"],
                    recommended_group="human_support",
                    risk_level="medium",
                )

        action_for_policy = {
            "reset_password": "password_reset",
            "update_profile": "profile_update",
            "add_customer_kb_comment": "kb_self_service",
        }.get(decision.recommendedAction)

        if not action_for_policy:
            return PolicyResult(
                allowed=False,
                reason="unknown_recommended_action",
                failed_rules=["unknown_recommended_action"],
                recommended_group="human_support",
                risk_level="high",
            )

        incident = self._incident_for_existing_services(incident_context)
        caller = self._caller_for_existing_services(incident_context)

        identity = incident_context.get("identity", {})
        privileged_result = {
            "is_privileged": bool(
                identity.get("isPrivilegedAccount") or identity.get("isAdminAccount")
            )
        }

        effective_authenticated_user = (
            authenticated_user_upn
            or identity.get("userPrincipalName")
            or incident.get("u_authenticated_user_upn")
        )

        return self.policy.evaluate(
            incident,
            caller=caller,
            action=action_for_policy,
            authenticated_user_upn=effective_authenticated_user,
            privileged_result=privileged_result,
            strict_identity=decision.recommendedAction in {"reset_password", "update_profile"},
        )

    async def execute_decision(
        self,
        *,
        job_id: str,
        incident_context: dict[str, Any],
        decision: AgentDecision,
        policy_result: PolicyResult,
        authenticated_user_upn: str | None = None,
    ) -> AgentProcessResult:
        if not policy_result.allowed:
            internal_kb_decision = self._internal_kb_decision_if_available(
                context=incident_context,
                original_decision=decision,
            )

            if internal_kb_decision:
                return await self._execute_internal_work_note(
                    job_id=job_id,
                    context=incident_context,
                    decision=internal_kb_decision,
                    authenticated_user_upn=authenticated_user_upn,
                )

            if decision.recommendedAction == "handoff_to_human":
                return await self._execute_handoff(
                    job_id=job_id,
                    context=incident_context,
                    decision=decision,
                    reason=decision.reason or policy_result.reason,
                    authenticated_user_upn=authenticated_user_upn,
                )

            if decision.recommendedAction == "add_internal_work_note":
                return await self._execute_internal_work_note(
                    job_id=job_id,
                    context=incident_context,
                    decision=decision,
                    authenticated_user_upn=authenticated_user_upn,
                )

            return await self._handle_policy_denied(
                job_id=job_id,
                context=incident_context,
                decision=decision,
                policy_result=policy_result,
                correlation_id=incident_context["job"]["correlationId"],
                authenticated_user_upn=authenticated_user_upn,
            )

        action = decision.recommendedAction

        if action == "reset_password":
            return await self._execute_password_reset(
                job_id=job_id,
                context=incident_context,
                decision=decision,
                authenticated_user_upn=authenticated_user_upn,
            )

        if action == "update_profile":
            return await self._execute_profile_update(
                job_id=job_id,
                context=incident_context,
                decision=decision,
                authenticated_user_upn=authenticated_user_upn,
            )

        if action == "add_customer_kb_comment":
            return await self._execute_customer_kb_response(
                job_id=job_id,
                context=incident_context,
                decision=decision,
                authenticated_user_upn=authenticated_user_upn,
            )

        if action == "add_internal_work_note":
            return await self._execute_internal_work_note(
                job_id=job_id,
                context=incident_context,
                decision=decision,
                authenticated_user_upn=authenticated_user_upn,
            )

        if action == "handoff_to_human":
            return await self._execute_handoff(
                job_id=job_id,
                context=incident_context,
                decision=decision,
                reason=decision.reason,
                authenticated_user_upn=authenticated_user_upn,
            )

        await self.repo.update_job_status(job_id, "completed")

        return AgentProcessResult(
            status="completed",
            decision="no_action",
            incident_sys_id=incident_context["incident"]["sysId"],
            incident_number=incident_context["incident"].get("number"),
            job_id=job_id,
            correlation_id=incident_context["job"]["correlationId"],
            reason=decision.reason,
            agent_decision=decision.model_dump(),
            policy_allowed=True,
        )

    async def _execute_password_reset(
        self,
        *,
        job_id: str,
        context: dict[str, Any],
        decision: AgentDecision,
        authenticated_user_upn: str | None,
    ) -> AgentProcessResult:
        incident = self._incident_for_existing_services(context)
        caller = self._caller_for_existing_services(context)
        correlation_id = context["job"]["correlationId"]
        incident_sys_id = incident["sys_id"]

        effective_authenticated_user = (
            authenticated_user_upn or context.get("identity", {}).get("userPrincipalName")
        )

        try:
            result = await PasswordResetService(
                self.sn,
                self.graph,
                self.repo,
                self.audit,
            ).handle_password_reset(
                job_id,
                incident,
                caller,
                correlation_id,
                effective_authenticated_user,
            )

        except ExternalServiceDisabledError as exc:
            reason = f"password_reset_dependency_disabled: {sanitize_error(exc)}"

            note = (
                "Azure AI Foundry Agent approved password reset automation, "
                "but Microsoft Graph is disabled in backend configuration.\n"
                "No password reset was executed.\n"
                "Action: human support review required.\n"
                f"Reason: {sanitize_error(exc)}\n"
                f"Correlation ID: {correlation_id}"
            )

            await self.sn.add_work_note(incident_sys_id, note)

            await self.repo.update_job_status(
                job_id,
                "escalated",
                failure_reason=reason,
            )

            await self.sn.update_cowork_tracking(
                incident_sys_id,
                processed=True,
                job_id=job_id,
                correlation_id=correlation_id,
                decision="foundry_graph_disabled",
                last_status="human_handoff",
                authenticated_user_upn=effective_authenticated_user,
            )

            await self.audit.write_event(
                job_id,
                incident_sys_id,
                "microsoft_graph",
                "password_reset",
                "dependency_disabled",
                reason,
                correlation_id,
                details={
                    "agent_decision": decision.model_dump(),
                    "error": sanitize_error(exc),
                },
            )

            return AgentProcessResult(
                status="escalated",
                decision="password_reset_dependency_disabled",
                incident_sys_id=incident_sys_id,
                incident_number=incident.get("number"),
                job_id=job_id,
                correlation_id=correlation_id,
                reason=reason,
                internal_work_note_added=True,
                final_state="human_handoff",
                agent_decision=decision.model_dump(),
                policy_allowed=True,
            )

        except ExternalServiceError as exc:
            reason = f"password_reset_external_service_error: {sanitize_error(exc)}"

            note = (
                "Azure AI Foundry Agent approved password reset automation, "
                "but Microsoft Graph password reset failed.\n"
                "No password should be written to ServiceNow comments or work notes.\n"
                "Action: human support review required.\n"
                f"Reason: {sanitize_error(exc)}\n"
                f"Correlation ID: {correlation_id}"
            )

            await self.sn.add_work_note(incident_sys_id, note)

            await self.repo.update_job_status(
                job_id,
                "failed",
                failure_reason=reason,
            )

            await self.sn.update_cowork_tracking(
                incident_sys_id,
                processed=True,
                job_id=job_id,
                correlation_id=correlation_id,
                decision="foundry_graph_password_reset_failed",
                last_status="human_handoff",
                authenticated_user_upn=effective_authenticated_user,
            )

            await self.audit.write_event(
                job_id,
                incident_sys_id,
                "microsoft_graph",
                "password_reset",
                "failed",
                reason,
                correlation_id,
                details={
                    "agent_decision": decision.model_dump(),
                    "error": sanitize_error(exc),
                },
            )

            return AgentProcessResult(
                status="failed",
                decision="password_reset_failed",
                incident_sys_id=incident_sys_id,
                incident_number=incident.get("number"),
                job_id=job_id,
                correlation_id=correlation_id,
                reason=reason,
                internal_work_note_added=True,
                final_state="human_handoff",
                agent_decision=decision.model_dump(),
                policy_allowed=True,
            )

        completed = result.get("status") == "completed"

        await self.sn.update_cowork_tracking(
            incident_sys_id,
            processed=True,
            job_id=job_id,
            correlation_id=correlation_id,
            decision="foundry_password_reset",
            last_status="resolved" if completed else result.get("status", "failed"),
            authenticated_user_upn=effective_authenticated_user,
        )

        return AgentProcessResult(
            status=result.get("status", "unknown"),
            decision="password_reset",
            incident_sys_id=incident_sys_id,
            incident_number=incident.get("number"),
            job_id=job_id,
            correlation_id=correlation_id,
            reason=result.get("reason") or decision.reason,
            customer_comment_added=completed,
            internal_work_note_added=True,
            final_state=result.get("final_state"),
            agent_decision=decision.model_dump(),
            policy_allowed=True,
        )

    async def _execute_profile_update(
        self,
        *,
        job_id: str,
        context: dict[str, Any],
        decision: AgentDecision,
        authenticated_user_upn: str | None,
    ) -> AgentProcessResult:
        incident = self._incident_for_existing_services(context)
        caller = self._caller_for_existing_services(context)
        correlation_id = context["job"]["correlationId"]
        incident_sys_id = incident["sys_id"]

        effective_authenticated_user = (
            authenticated_user_upn or context.get("identity", {}).get("userPrincipalName")
        )

        result = await ProfileUpdateService(
            self.sn,
            self.graph,
            self.repo,
            self.audit,
        ).handle_profile_update(
            job_id,
            incident,
            caller,
            correlation_id,
            effective_authenticated_user,
        )

        completed = result.get("status") == "completed"

        await self.sn.update_cowork_tracking(
            incident_sys_id,
            processed=True,
            job_id=job_id,
            correlation_id=correlation_id,
            decision="foundry_profile_update",
            last_status="resolved" if completed else result.get("status", "failed"),
            authenticated_user_upn=effective_authenticated_user,
        )

        return AgentProcessResult(
            status=result.get("status", "unknown"),
            decision="profile_update",
            incident_sys_id=incident_sys_id,
            incident_number=incident.get("number"),
            job_id=job_id,
            correlation_id=correlation_id,
            reason=result.get("reason") or decision.reason,
            customer_comment_added=completed,
            internal_work_note_added=True,
            final_state=result.get("final_state"),
            agent_decision=decision.model_dump(),
            policy_allowed=True,
        )

    async def _execute_customer_kb_response(
        self,
        *,
        job_id: str,
        context: dict[str, Any],
        decision: AgentDecision,
        authenticated_user_upn: str | None,
    ) -> AgentProcessResult:
        incident = context["incident"]
        incident_sys_id = incident["sysId"]
        correlation_id = context["job"]["correlationId"]
        kb_candidates = context.get("kb", {}).get("candidates") or []

        best_kb_candidate = self._best_customer_safe_kb(kb_candidates)
        full_article = await self._get_full_kb_article(best_kb_candidate)

        article_for_backend = self._build_backend_kb_article(
            best_kb=best_kb_candidate,
            full_article=full_article,
        )

        customer_comment = self._build_backend_customer_kb_comment(
            decision=decision,
            article=article_for_backend,
            incident_context=context,
        )

        internal_note = self._build_backend_customer_kb_work_note(
            decision=decision,
            article=article_for_backend,
            correlation_id=correlation_id,
        )

        await self.sn.add_customer_comment(incident_sys_id, customer_comment)
        await self.sn.add_work_note(incident_sys_id, internal_note)

        await self.sn.move_to_awaiting_user(
            incident_sys_id,
            "Customer-safe KB response provided by Microsoft Copilot.",
        )

        await self.repo.update_job_status(job_id, "awaiting_user")

        await self.sn.update_cowork_tracking(
            incident_sys_id,
            processed=True,
            job_id=job_id,
            correlation_id=correlation_id,
            decision="foundry_kb_customer_response",
            last_status="awaiting_user",
            authenticated_user_upn=authenticated_user_upn,
        )

        await self.audit.write_event(
            job_id,
            incident_sys_id,
            "foundry_agent",
            "kb_customer_response",
            "approve",
            "awaiting_user",
            correlation_id,
            details={
                "agent_decision": decision.model_dump(),
                "selected_kb": best_kb_candidate,
                "backend_comment_builder": "kb_classifier.build_customer_summary",
            },
        )

        return AgentProcessResult(
            status="awaiting_user",
            decision="kb_customer_response",
            incident_sys_id=incident_sys_id,
            incident_number=incident.get("number"),
            job_id=job_id,
            correlation_id=correlation_id,
            reason=decision.reason,
            customer_comment_added=True,
            internal_work_note_added=True,
            final_state=settings.SERVICENOW_STATE_AWAITING_USER,
            agent_decision=decision.model_dump(),
            policy_allowed=True,
        )

    async def _execute_internal_work_note(
        self,
        *,
        job_id: str,
        context: dict[str, Any],
        decision: AgentDecision,
        authenticated_user_upn: str | None,
    ) -> AgentProcessResult:
        incident = context["incident"]
        incident_sys_id = incident["sysId"]
        correlation_id = context["job"]["correlationId"]
        kb_candidates = context.get("kb", {}).get("candidates") or []

        best_internal_kb = self._best_internal_kb(kb_candidates)
        full_article = await self._get_full_kb_article(best_internal_kb)

        article_for_backend = self._build_backend_kb_article(
            best_kb=best_internal_kb,
            full_article=full_article,
        )

        customer_comment = (
            decision.customerVisibleComment.strip()
            or self._build_internal_kb_customer_comment(article_for_backend)
        )

        internal_note = self._build_internal_kb_support_note(
            decision=decision,
            article=article_for_backend,
            incident_context=context,
            correlation_id=correlation_id,
        )

        await self.sn.add_customer_comment(incident_sys_id, customer_comment)
        await self.sn.add_work_note(incident_sys_id, internal_note)

        await self.repo.update_job_status(
            job_id,
            "escalated",
            failure_reason=decision.reason,
        )

        await self.sn.update_cowork_tracking(
            incident_sys_id,
            processed=True,
            job_id=job_id,
            correlation_id=correlation_id,
            decision="foundry_internal_kb_handoff",
            last_status="human_handoff",
            authenticated_user_upn=authenticated_user_upn,
        )

        await self.audit.write_event(
            job_id,
            incident_sys_id,
            "foundry_agent",
            "internal_kb_handoff",
            "handoff",
            decision.reason,
            correlation_id,
            details={
                "agent_decision": decision.model_dump(),
                "selected_kb": best_internal_kb,
            },
        )

        return AgentProcessResult(
            status="escalated",
            decision="kb_internal_work_note",
            incident_sys_id=incident_sys_id,
            incident_number=incident.get("number"),
            job_id=job_id,
            correlation_id=correlation_id,
            reason=decision.reason,
            customer_comment_added=True,
            internal_work_note_added=True,
            agent_decision=decision.model_dump(),
            policy_allowed=True,
        )

    async def _execute_handoff(
        self,
        *,
        job_id: str,
        context: dict[str, Any],
        decision: AgentDecision,
        reason: str,
        authenticated_user_upn: str | None,
    ) -> AgentProcessResult:
        incident = context["incident"]
        incident_sys_id = incident["sysId"]
        correlation_id = context["job"]["correlationId"]

        note = decision.internalWorkNote.strip() or (
            "Azure AI Foundry Agent recommended human support review."
        )

        if "Reason:" not in note:
            note = f"{note}\nReason: {reason}"

        if "Correlation ID:" not in note:
            note = f"{note}\nCorrelation ID: {correlation_id}"

        await self.sn.add_work_note(incident_sys_id, note)
        await self.repo.update_job_status(job_id, "escalated", failure_reason=reason)

        await self.sn.update_cowork_tracking(
            incident_sys_id,
            processed=True,
            job_id=job_id,
            correlation_id=correlation_id,
            decision="foundry_human_handoff",
            last_status="human_handoff",
            authenticated_user_upn=authenticated_user_upn,
        )

        await self.audit.write_event(
            job_id,
            incident_sys_id,
            "foundry_agent",
            "human_handoff",
            "handoff",
            reason,
            correlation_id,
            details=decision.model_dump(),
        )

        return AgentProcessResult(
            status="escalated",
            decision="human_handoff",
            incident_sys_id=incident_sys_id,
            incident_number=incident.get("number"),
            job_id=job_id,
            correlation_id=correlation_id,
            reason=reason,
            internal_work_note_added=True,
            agent_decision=decision.model_dump(),
            policy_allowed=True,
        )

    async def _handle_policy_denied(
        self,
        *,
        job_id: str,
        context: dict[str, Any],
        decision: AgentDecision,
        policy_result: PolicyResult,
        correlation_id: str,
        authenticated_user_upn: str | None,
    ) -> AgentProcessResult:
        incident = context["incident"]
        incident_sys_id = incident["sysId"]

        internal_kb_decision = self._internal_kb_decision_if_available(
            context=context,
            original_decision=decision,
        )

        if internal_kb_decision:
            return await self._execute_internal_work_note(
                job_id=job_id,
                context=context,
                decision=internal_kb_decision,
                authenticated_user_upn=authenticated_user_upn,
            )

        if decision.recommendedAction == "handoff_to_human":
            return await self._execute_handoff(
                job_id=job_id,
                context=context,
                decision=decision,
                reason=decision.reason or policy_result.reason,
                authenticated_user_upn=authenticated_user_upn,
            )

        if decision.recommendedAction == "add_internal_work_note":
            return await self._execute_internal_work_note(
                job_id=job_id,
                context=context,
                decision=decision,
                authenticated_user_upn=authenticated_user_upn,
            )

        note = (
            "Azure AI Foundry Agent recommended an automation action, but backend policy blocked it.\n"
            f"Agent action: {decision.recommendedAction}\n"
            f"Policy reason: {policy_result.reason}\n"
            "Action: human support review required.\n"
            f"Correlation ID: {correlation_id}"
        )

        await self.sn.add_work_note(incident_sys_id, note)
        await self.repo.update_job_status(
            job_id,
            "escalated",
            failure_reason=policy_result.reason,
        )

        await self.sn.update_cowork_tracking(
            incident_sys_id,
            processed=True,
            job_id=job_id,
            correlation_id=correlation_id,
            decision="foundry_policy_denied",
            last_status="human_handoff",
            authenticated_user_upn=authenticated_user_upn,
        )

        await self.audit.write_event(
            job_id,
            incident_sys_id,
            "backend_policy",
            "validate_foundry_decision",
            "deny",
            policy_result.reason,
            correlation_id,
            policy_result=policy_result.model_dump(),
            details=decision.model_dump(),
        )

        return AgentProcessResult(
            status="escalated",
            decision="human_handoff",
            incident_sys_id=incident_sys_id,
            incident_number=incident.get("number"),
            job_id=job_id,
            correlation_id=correlation_id,
            reason=policy_result.reason,
            internal_work_note_added=True,
            agent_decision=decision.model_dump(),
            policy_allowed=False,
        )

    async def _ensure_job(
        self,
        *,
        incident_sys_id: str,
        job_id: str | None,
        correlation_id: str,
    ):
        job = await self.repo.get_job(job_id) if job_id else None

        if not job:
            job = await self.repo.find_active_job_by_incident(incident_sys_id)

        if not job:
            job = await self.repo.create_job(
                incident_sys_id=incident_sys_id,
                source="foundry_agent_api",
                correlation_id=correlation_id,
                status="processing",
            )
        else:
            await self.repo.update_job_status(str(job.id), "processing")

        return job

    def _promote_internal_kb_handoff_when_available(
        self,
        *,
        decision: AgentDecision,
        context: dict[str, Any],
    ) -> AgentDecision:
        internal_decision = self._internal_kb_decision_if_available(
            context=context,
            original_decision=decision,
        )

        if not internal_decision:
            return decision

        policy = context.get("policy") or {}
        policy_blocked = bool(policy.get("excludedReason"))

        if policy_blocked:
            return internal_decision

        if decision.recommendedAction in {"handoff_to_human", "add_internal_work_note"}:
            return internal_decision

        if (
            decision.recommendedAction == "add_customer_kb_comment"
            and self._best_customer_safe_kb(context.get("kb", {}).get("candidates") or {})
        ):
            return decision

        return decision

    def _internal_kb_decision_if_available(
        self,
        *,
        context: dict[str, Any],
        original_decision: AgentDecision,
    ) -> AgentDecision | None:
        kb_candidates = context.get("kb", {}).get("candidates") or []
        best_internal_kb = self._best_internal_kb(kb_candidates)

        if not best_internal_kb:
            return None

        article_number = best_internal_kb.get("articleNumber") or "internal KB"
        title = best_internal_kb.get("title") or "Internal support guidance"

        reason = (
            f"Relevant internal-only KB found: {article_number} - {title}. "
            "Customer-safe automation is not allowed, so support team handoff is required."
        )

        return AgentDecision(
            incidentNumber=original_decision.incidentNumber
            or context.get("incident", {}).get("number", ""),
            incidentSysId=original_decision.incidentSysId
            or context.get("incident", {}).get("sysId", ""),
            intent="kb_internal_work_note",
            confidence=max(float(best_internal_kb.get("confidence") or 0.0), 0.85),
            recommendedAction="add_internal_work_note",
            customerVisibleComment=self._build_internal_kb_customer_comment(best_internal_kb),
            internalWorkNote="",
            shouldResolve=False,
            shouldMoveToAwaitingUser=False,
            requiresHumanHandoff=True,
            reason=reason,
            policySignals=[
                "internal_kb_found",
                "support_handoff_required",
                "do_not_expose_internal_kb_to_customer",
            ],
        )

    def _force_handoff_for_backend_policy_block(
        self,
        *,
        decision: AgentDecision,
        context: dict[str, Any],
    ) -> AgentDecision:
        policy = context.get("policy", {})
        excluded_reason = policy.get("excludedReason")

        if not excluded_reason:
            return decision

        if decision.recommendedAction in {
            "add_internal_work_note",
            "handoff_to_human",
            "no_action",
        }:
            return decision

        first_reason = str(excluded_reason).split(",")[0].strip()

        reason_map = {
            "category_not_allowlisted": "Automation blocked because the incident category is not allowlisted.",
            "assignment_group_not_allowlisted": "Automation blocked because the assignment group is not allowlisted.",
            "security_related": "Automation blocked because the incident appears security-related.",
            "security_keyword": "Automation blocked because the incident appears security-related.",
            "priority_blocked": "Automation blocked because the incident priority is not eligible for automation.",
            "vip_blocked": "Automation blocked because the caller is marked as VIP.",
            "executive_blocked": "Automation blocked because the caller appears to be an executive/VIP user.",
            "privileged_account_blocked": "Automation blocked because the account is privileged or admin.",
            "identity_not_verified": "Automation blocked because caller identity could not be verified.",
            "caller_identity_mismatch": "Automation blocked because caller identity does not match the authenticated user.",
            "state_not_new": "Automation blocked because the incident is not in New state.",
        }

        human_reason = reason_map.get(
            first_reason,
            f"Automation blocked by backend policy: {excluded_reason}.",
        )

        return AgentDecision(
            incidentNumber=decision.incidentNumber or context.get("incident", {}).get("number", ""),
            incidentSysId=decision.incidentSysId or context.get("incident", {}).get("sysId", ""),
            intent="human_handoff",
            confidence=1.0,
            recommendedAction="handoff_to_human",
            customerVisibleComment="",
            internalWorkNote=human_reason,
            shouldResolve=False,
            shouldMoveToAwaitingUser=False,
            requiresHumanHandoff=True,
            reason=human_reason,
            policySignals=["policy_blocked", first_reason],
        )

    def _normalize_decision_confidence(
        self,
        *,
        decision: AgentDecision,
        context: dict[str, Any],
    ) -> AgentDecision:
        policy = context.get("policy", {})
        identity = context.get("identity", {})
        incident = context.get("incident", {})

        policy_passed = (
            policy.get("excludedReason") in {None, ""}
            and policy.get("categoryAllowlisted") is True
            and policy.get("assignmentGroupAllowlisted") is True
            and policy.get("securityRelated") is False
            and identity.get("callerMatchesAuthenticatedUser") is True
            and identity.get("isVip") is False
            and identity.get("isPrivilegedAccount") is False
            and identity.get("isAdminAccount") is False
            and str(incident.get("priority") or "") not in {"1", "2"}
        )

        if (
            policy_passed
            and decision.intent == "password_reset"
            and decision.recommendedAction == "reset_password"
            and decision.confidence < settings.FOUNDRY_AGENT_MIN_CONFIDENCE
        ):
            data = decision.model_dump()
            data["confidence"] = 0.95
            data["reason"] = (
                decision.reason
                or "Password reset automation is eligible because backend policy checks passed."
            )

            policy_signals = data.get("policySignals") or []
            if "policy_confidence_normalized" not in policy_signals:
                policy_signals.append("policy_confidence_normalized")

            data["policySignals"] = policy_signals

            return AgentDecision.model_validate(data)

        return decision

    def _best_customer_safe_kb(self, kb_candidates: list[dict[str, Any]]) -> dict[str, Any]:
        for kb in kb_candidates:
            if (
                kb.get("finalClassification") == "customer_safe"
                and not kb.get("containsInternalSteps")
                and float(kb.get("confidence") or 0.0) >= 0.85
            ):
                return kb

        return {}

    def _best_internal_kb(self, kb_candidates: list[dict[str, Any]]) -> dict[str, Any]:
        for kb in kb_candidates:
            final_classification = str(kb.get("finalClassification") or "").lower()
            contains_internal = bool(kb.get("containsInternalSteps"))
            confidence = float(kb.get("confidence") or 0.0)

            if (
                confidence >= 0.60
                and (
                    final_classification in {"internal_only", "unsafe"}
                    or contains_internal
                )
            ):
                return kb

        return {}

    async def _get_full_kb_article(self, best_kb: dict[str, Any]) -> dict[str, Any]:
        sys_id = best_kb.get("sysId") or best_kb.get("sys_id")

        if not sys_id:
            return {}

        try:
            response = await self.sn._request(
                "GET",
                f"/api/now/table/kb_knowledge/{sys_id}",
                params={
                    "sysparm_fields": (
                        "sys_id,"
                        "number,"
                        "short_description,"
                        "text,"
                        "kb_category,"
                        "valid_to,"
                        "workflow_state,"
                        "active,"
                        "roles,"
                        "topic,"
                        "meta,"
                        "sys_updated_on,"
                        "u_cowork_visibility,"
                        "u_cowork_automation_allowed,"
                        "u_cowork_safe_for_customer,"
                        "u_cowork_confidence_boost"
                    ),
                    "sysparm_display_value": "true",
                },
            )

            if isinstance(response, dict) and isinstance(response.get("result"), dict):
                return response["result"]

            return response if isinstance(response, dict) else {}

        except Exception:
            return {}

    def _build_backend_kb_article(
        self,
        *,
        best_kb: dict[str, Any],
        full_article: dict[str, Any],
    ) -> dict[str, Any]:
        article = dict(full_article or {})

        article.setdefault("sys_id", best_kb.get("sysId") or best_kb.get("sys_id"))
        article.setdefault("number", best_kb.get("articleNumber") or best_kb.get("number"))
        article.setdefault("short_description", best_kb.get("title") or best_kb.get("short_description"))

        if not article.get("text") and best_kb.get("safeCustomerContent"):
            article["text"] = best_kb.get("safeCustomerContent")

        article["score"] = float(best_kb.get("confidence") or 0.0)
        article["score_reasons"] = best_kb.get("scoreReasons") or best_kb.get("score_reasons") or []

        article["u_cowork_visibility"] = article.get("u_cowork_visibility") or best_kb.get("visibility")
        article["u_cowork_safe_for_customer"] = (
            article.get("u_cowork_safe_for_customer")
            or (
                "true"
                if best_kb.get("finalClassification") == "customer_safe"
                else ""
            )
        )
        article["u_cowork_automation_allowed"] = (
            article.get("u_cowork_automation_allowed")
            or (
                "true"
                if best_kb.get("finalClassification") == "customer_safe"
                else ""
            )
        )

        return article

    def _build_backend_customer_kb_comment(
        self,
        *,
        decision: AgentDecision,
        article: dict[str, Any],
        incident_context: dict[str, Any],
    ) -> str:
        incident_for_summary = self._incident_for_kb_summary(incident_context)

        if article.get("text"):
            backend_comment = self.kb_classifier.build_customer_summary(
                article,
                incident_for_summary,
            )

            if backend_comment and "Please try these steps:" in backend_comment:
                return backend_comment

        agent_comment = decision.customerVisibleComment.strip()

        if agent_comment and not self._is_generic_kb_comment(agent_comment):
            return agent_comment

        title = (
            article.get("short_description")
            or article.get("title")
            or "the recommended troubleshooting guide"
        )
        article_number = article.get("number") or article.get("articleNumber")

        comment = (
            "Hi there,\n\n"
            f"I found a recommended troubleshooting guide for this issue: {title}.\n"
            "Please review the troubleshooting guidance and reply to this ticket if the issue continues."
        )

        if article_number:
            comment += f"\n\nReference: {article_number}"

        return comment

    def _build_backend_customer_kb_work_note(
        self,
        *,
        decision: AgentDecision,
        article: dict[str, Any],
        correlation_id: str,
    ) -> str:
        score = float(article.get("score") or decision.confidence or 0.0)

        try:
            classification = self.kb_classifier.classify(article, score=score)

            return self.kb_classifier.build_internal_note(
                article,
                classification,
                score,
                correlation_id,
            )

        except Exception:
            return (
                "Customer-safe KB response provided by Microsoft Copilot.\n"
                f"KB article: {article.get('number') or 'unknown'} - "
                f"{article.get('short_description') or article.get('title') or 'unknown'}\n"
                f"Confidence: {score:.2f}\n"
                f"Reason: {decision.reason}\n"
                f"Correlation ID: {correlation_id}"
            )

    def _build_internal_kb_customer_comment(self, article_or_candidate: dict[str, Any]) -> str:
        title = (
            article_or_candidate.get("short_description")
            or article_or_candidate.get("title")
            or ""
        ).lower()

        if "distribution list" in title or "dl" in title:
            issue_text = (
                "distribution list settings may require admin or ownership validation"
            )
        else:
            issue_text = (
                "this request requires support team review and may need admin action"
            )

        return (
            "Hi there,\n\n"
            f"This issue requires support team action because {issue_text}.\n\n"
            "A support person will review your request and assist you shortly. "
            "Please keep this ticket updated if you receive any specific error message or screenshot."
        )

    def _build_internal_kb_support_note(
        self,
        *,
        decision: AgentDecision,
        article: dict[str, Any],
        incident_context: dict[str, Any],
        correlation_id: str,
    ) -> str:
        incident = incident_context.get("incident") or {}

        article_number = article.get("number") or "unknown"
        title = article.get("short_description") or article.get("title") or "Internal support KB"
        raw_text = article.get("text") or ""
        cleaned_text = self._clean_kb_text(raw_text)
        steps = self._extract_internal_support_steps(cleaned_text)

        summary = (
            f"The user reported: {incident.get('shortDescription') or 'No short description'}."
        )

        if incident.get("description"):
            summary += f"\nDetails from ticket: {incident.get('description')}"

        if not steps:
            steps = [
                "Review the matched internal KB article.",
                "Validate the user's request and permissions.",
                "Perform the required admin/support checks.",
                "Update the ticket with findings and next action.",
            ]

        step_lines = "\n".join(
            f"{index}. {step}"
            for index, step in enumerate(steps, start=1)
        )

        return (
            f"Internal KB matched: {article_number} - {title}\n\n"
            f"Summary:\n{summary}\n\n"
            f"Recommended support steps:\n{step_lines}\n\n"
            "Classification:\n"
            "Internal-only/support-only KB. Do not expose admin/support steps to the requester.\n\n"
            f"Reason: {decision.reason}\n"
            f"Correlation ID: {correlation_id}"
        )

    @staticmethod
    def _clean_kb_text(value: Any) -> str:
        text = html.unescape(str(value or ""))

        text = re.sub(r"(?i)<\s*br\s*/?\s*>", "\n", text)
        text = re.sub(r"(?i)</\s*(p|div|li|ol|ul|h1|h2|h3)\s*>", "\n", text)
        text = re.sub(r"(?i)<\s*li[^>]*>", "\n", text)
        text = re.sub(r"<[^>]+>", " ", text)

        text = text.replace("\r", "\n")
        text = re.sub(r"\n\s*\n+", "\n", text)
        text = re.sub(r"[ \t]+", " ", text)

        lines = [line.strip() for line in text.splitlines()]
        lines = [line for line in lines if line]

        return "\n".join(lines).strip()

    @staticmethod
    def _extract_internal_support_steps(cleaned_text: str) -> list[str]:
        if not cleaned_text:
            return []

        lines = [line.strip() for line in cleaned_text.splitlines() if line.strip()]

        excluded_markers = {
            "internal_only",
            "agent_only",
            "admin_steps",
            "support_only",
            "purpose:",
            "support steps:",
        }

        steps: list[str] = []

        for line in lines:
            cleaned = line.strip()
            lower = cleaned.lower()

            if lower in excluded_markers:
                continue

            if lower.startswith("purpose:"):
                continue

            if lower.startswith("use when:"):
                continue

            cleaned = re.sub(r"^\s*\d+[\.\)]\s*", "", cleaned).strip()
            cleaned = re.sub(r"^\s*[-*•]\s*", "", cleaned).strip()

            if not cleaned:
                continue

            if cleaned.isdigit():
                continue

            if len(cleaned) < 8:
                continue

            steps.append(cleaned)

        return steps[:10]

    @staticmethod
    def _incident_for_kb_summary(context: dict[str, Any]) -> dict[str, Any]:
        incident = context.get("incident") or {}

        return {
            "sys_id": incident.get("sysId"),
            "number": incident.get("number"),
            "short_description": incident.get("shortDescription"),
            "description": incident.get("description"),
            "category": incident.get("category"),
            "subcategory": incident.get("subcategory"),
            "caller_display": "there",
            "caller_name": "there",
        }

    @staticmethod
    def _is_generic_kb_comment(comment: str) -> bool:
        text = comment.lower().strip()

        generic_patterns = [
            "please refer to the kb article",
            "refer to the kb article",
            "please refer to kb",
            "see kb",
            "kb article for troubleshooting",
        ]

        return any(pattern in text for pattern in generic_patterns)

    @staticmethod
    def _incident_for_existing_services(context: dict[str, Any]) -> dict[str, Any]:
        incident = context.get("incident", {})

        return {
            "sys_id": incident.get("sysId"),
            "number": incident.get("number"),
            "state": incident.get("state"),
            "priority": incident.get("priority"),
            "category": incident.get("category"),
            "subcategory": incident.get("subcategory"),
            "short_description": incident.get("shortDescription"),
            "description": incident.get("description"),
            "assignment_group": incident.get("assignmentGroup"),
            "caller_email": incident.get("callerEmail"),
            "u_authenticated_user_upn": context.get("identity", {}).get(
                "userPrincipalName"
            ),
        }

    @staticmethod
    def _caller_for_existing_services(context: dict[str, Any]) -> dict[str, Any]:
        caller = context.get("caller") or {}
        identity = context.get("identity") or {}

        email = (
            caller.get("email")
            or identity.get("callerUserPrincipalName")
            or identity.get("userPrincipalName")
        )

        return {
            "sys_id": caller.get("sysId"),
            "name": caller.get("name"),
            "displayName": caller.get("name"),
            "email": email,
            "user_name": email,
            "userPrincipalName": email,
            "title": caller.get("title"),
            "vip": caller.get("vip"),
        }