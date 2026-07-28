from __future__ import annotations

from typing import Any

from app.db.repository import Repository
from app.schemas.foundry_agent import AgentDecision, AgentProcessResult
from app.services.audit_service import AuditService
from app.services.automation_runbook_client import AutomationRunbookClient
from app.services.catalog_task_context_builder import CatalogTaskContextBuilder
from app.services.dl_fulfillment_service import DLFulfillmentService
from app.services.dl_policy_validator import DLPolicyValidator
from app.services.dl_powershell_script_builder import build_create_dl_powershell_script
from app.services.foundry_agent_client import FoundryAgentClient
from app.services.policy_engine import PolicyResult
from app.services.servicenow_client import ServiceNowClient
from app.utils.correlation import new_correlation_id
from app.utils.sanitization import sanitize_error


class DLAgentOrchestrationService:
    """
    Backend orchestration layer for the DL creation catalog automation path.

    Sibling to AgentOrchestrationService (not folded into it) since the DL flow
    is catalog-task-shaped, not incident-shaped, and is a two-round flow:
    round 1 proposes a work note for human approval; round 2 (triggered by
    CatalogTaskProcessor.process_approval_comment after approval) executes the
    actual Exchange Online creation.
    """

    AUTOMATION_ACTIONS = {"create_distribution_list"}
    # post_dl_approval_work_note is deliberately NOT here: it still goes through
    # DLPolicyValidator (with approval_confirmed=False) so a structurally invalid
    # name/blocked-keyword request never even reaches a human approver.
    SAFE_NON_AUTOMATION_ACTIONS = {
        "request_more_info",
        "handoff_to_human",
    }

    def __init__(
        self,
        repo: Repository,
        servicenow_client: ServiceNowClient,
        foundry_agent_client: FoundryAgentClient,
        automation_runbook_client: AutomationRunbookClient | None = None,
    ) -> None:
        self.repo = repo
        self.sn = servicenow_client
        self.foundry = foundry_agent_client
        self.runbook = automation_runbook_client or AutomationRunbookClient()
        self.audit = AuditService(repo)
        self.policy = DLPolicyValidator()
        self.context_builder = CatalogTaskContextBuilder(servicenow_client)

    async def build_context(
        self,
        *,
        task_sys_id: str,
        job_id: str | None,
        correlation_id: str | None,
        dl_request_override: dict[str, Any] | None = None,
        approval_confirmed: bool = False,
    ) -> dict[str, Any]:
        return await self.context_builder.build(
            task_sys_id=task_sys_id,
            job_id=job_id,
            correlation_id=correlation_id or new_correlation_id(),
            dl_request_override=dl_request_override,
            approval_confirmed=approval_confirmed,
        )

    async def process_job(
        self,
        *,
        task_sys_id: str,
        job_id: str | None = None,
        correlation_id: str | None = None,
        dl_request_override: dict[str, Any] | None = None,
        approval_confirmed: bool = False,
    ) -> AgentProcessResult:
        correlation_id = correlation_id or new_correlation_id()

        job = await self._ensure_job(
            task_sys_id=task_sys_id,
            job_id=job_id,
            correlation_id=correlation_id,
        )

        context = await self.build_context(
            task_sys_id=task_sys_id,
            job_id=str(job.id),
            correlation_id=correlation_id,
            dl_request_override=dl_request_override,
            approval_confirmed=approval_confirmed,
        )

        try:
            agent_response = await self.foundry.invoke(context)
        except Exception as exc:
            reason = f"foundry_agent_invocation_failed: {sanitize_error(exc)}"

            await self.sn.add_catalog_task_work_note(
                task_sys_id,
                f"Azure AI Foundry Agent invocation failed.\nCorrelation ID: {correlation_id}",
            )

            await self.repo.update_job_status(str(job.id), "failed", failure_reason="foundry_agent_invocation_failed")

            await self.audit.write_event(
                str(job.id), task_sys_id, "foundry_agent", "invoke", "error", "failed",
                correlation_id, details={"error": reason},
            )

            return AgentProcessResult(
                status="failed",
                decision="foundry_agent_invocation_failed",
                incident_sys_id=task_sys_id,
                job_id=str(job.id),
                correlation_id=correlation_id,
                reason=reason,
                internal_work_note_added=True,
                policy_allowed=False,
            )

        if not agent_response.success or not agent_response.decision:
            reason = agent_response.error or "foundry_agent_returned_no_decision"

            await self.sn.add_catalog_task_work_note(
                task_sys_id,
                f"Azure AI Foundry Agent did not return a valid decision. Reason: {reason}\nCorrelation ID: {correlation_id}",
            )

            await self.repo.update_job_status(str(job.id), "escalated", failure_reason=reason)

            await self.audit.write_event(
                str(job.id), task_sys_id, "foundry_agent", "decision", "handoff", reason,
                correlation_id, details={"agent_response": agent_response.model_dump()},
            )

            return AgentProcessResult(
                status="escalated",
                decision="human_handoff",
                incident_sys_id=task_sys_id,
                job_id=str(job.id),
                correlation_id=correlation_id,
                reason=reason,
                internal_work_note_added=True,
                policy_allowed=False,
            )

        decision = agent_response.decision

        await self.repo.update_job_intent(str(job.id), decision.intent)

        await self.audit.write_event(
            str(job.id), task_sys_id, "foundry_agent", "decision",
            decision.recommendedAction, "success", correlation_id, details=decision.model_dump(),
        )

        policy_result = await self.validate_decision_policy(
            dl_context=context,
            decision=decision,
            approval_confirmed=approval_confirmed,
        )

        await self.repo.create_policy_decision(
            job_id=str(job.id),
            incident_sys_id=task_sys_id,
            policy_name=policy_result.policy_name,
            passed=policy_result.allowed,
            reason=policy_result.reason,
        )

        return await self.execute_decision(
            job_id=str(job.id),
            dl_context=context,
            decision=decision,
            policy_result=policy_result,
        )

    async def validate_decision_policy(
        self,
        *,
        dl_context: dict[str, Any],
        decision: AgentDecision,
        approval_confirmed: bool = False,
    ) -> PolicyResult:
        if decision.recommendedAction in self.SAFE_NON_AUTOMATION_ACTIONS:
            return PolicyResult(
                allowed=True,
                reason=decision.reason or f"agent_recommended_{decision.recommendedAction}",
                failed_rules=[],
                risk_level="low",
            )

        dl_request = dl_context.get("dlRequest") or {}

        return self.policy.evaluate(
            dl_request,
            action="dl_creation",
            approval_confirmed=approval_confirmed,
        )

    async def execute_decision(
        self,
        *,
        job_id: str,
        dl_context: dict[str, Any],
        decision: AgentDecision,
        policy_result: PolicyResult,
    ) -> AgentProcessResult:
        task = dl_context.get("catalogTask") or {}
        task_sys_id = task.get("sysId")
        correlation_id = dl_context.get("job", {}).get("correlationId")
        dl_request = dl_context.get("dlRequest") or {}

        if not policy_result.allowed:
            note = (
                "Azure AI Foundry Agent recommended a DL action, but backend policy blocked it.\n"
                f"Agent action: {decision.recommendedAction}\n"
                f"Policy reason: {policy_result.reason}\n"
                f"Correlation ID: {correlation_id}"
            )

            await self.sn.add_catalog_task_work_note(task_sys_id, note)
            await self.repo.update_job_status(job_id, "escalated", failure_reason=policy_result.reason)

            await self.audit.write_event(
                job_id, task_sys_id, "backend_policy", "validate_foundry_decision", "deny",
                policy_result.reason, correlation_id, policy_result=policy_result.model_dump(),
                details=decision.model_dump(),
            )

            return AgentProcessResult(
                status="escalated",
                decision="human_handoff",
                incident_sys_id=task_sys_id,
                job_id=job_id,
                correlation_id=correlation_id,
                reason=policy_result.reason,
                internal_work_note_added=True,
                agent_decision=decision.model_dump(),
                policy_allowed=False,
            )

        action = decision.recommendedAction

        if action == "post_dl_approval_work_note":
            note = decision.internalWorkNote.strip() or (
                f"Proposed distribution list: {dl_request.get('display_name')}\n"
                f"Owners: {', '.join(dl_request.get('owners') or [])}\n"
                f"Members: {', '.join(dl_request.get('members') or [])}\n"
                "Reply APPROVE to proceed or REJECT to cancel."
            )

            # Attach the exact Exchange Online PowerShell the Runbook will run if
            # approved, built from the same dl_request fields the Runbook trigger
            # payload uses (AutomationRunbookClient.trigger_create_distribution_list),
            # so what the human reviews can't drift from what actually executes.
            script_preview = build_create_dl_powershell_script(dl_request)
            note = (
                f"{note}\n\n"
                "PowerShell to be run against Exchange Online if approved:\n"
                "-----\n"
                f"{script_preview}\n"
                "-----"
            )

            # Owners/members that don't look like an email/UPN could not be
            # resolved against ServiceNow (see dl_identity_resolver) and will
            # likely be rejected by Exchange Online if approved as-is.
            unresolvable = [
                identity
                for identity in (dl_request.get("owners") or []) + (dl_request.get("members") or [])
                if "@" not in identity
            ]
            if unresolvable:
                note = (
                    f"{note}\n\n"
                    "WARNING: could not resolve the following to an email/UPN - "
                    "Exchange Online will likely reject them if approved as-is:\n"
                    f"{', '.join(unresolvable)}"
                )

            await self.sn.add_catalog_task_work_note(task_sys_id, note)
            await self.repo.update_job_status(job_id, "awaiting_approval")

            await self.audit.write_event(
                job_id, task_sys_id, "foundry_agent", "dl_propose_approval", "approve",
                "awaiting_approval", correlation_id, details=decision.model_dump(),
            )

            return AgentProcessResult(
                status="awaiting_approval",
                decision="dl_propose_approval",
                incident_sys_id=task_sys_id,
                job_id=job_id,
                correlation_id=correlation_id,
                reason=decision.reason,
                internal_work_note_added=True,
                agent_decision=decision.model_dump(),
                policy_allowed=True,
            )

        if action == "request_more_info":
            await self.sn.add_catalog_task_comment(task_sys_id, decision.customerVisibleComment)
            await self.repo.update_job_status(job_id, "awaiting_user")

            await self.audit.write_event(
                job_id, task_sys_id, "foundry_agent", "dl_request_more_info", "handoff",
                "awaiting_user", correlation_id, details=decision.model_dump(),
            )

            return AgentProcessResult(
                status="awaiting_user",
                decision="dl_request_more_info",
                incident_sys_id=task_sys_id,
                job_id=job_id,
                correlation_id=correlation_id,
                reason=decision.reason,
                customer_comment_added=True,
                agent_decision=decision.model_dump(),
                policy_allowed=True,
            )

        if action == "create_distribution_list":
            result = await DLFulfillmentService(
                self.sn,
                self.runbook,
                self.repo,
                self.audit,
            ).initiate_dl_creation(
                job_id,
                task_sys_id,
                dl_request,
                correlation_id,
            )

            return AgentProcessResult(
                status=result.get("status", "unknown"),
                decision="create_distribution_list",
                incident_sys_id=task_sys_id,
                job_id=job_id,
                correlation_id=correlation_id,
                reason=result.get("reason") or decision.reason,
                internal_work_note_added=True,
                agent_decision=decision.model_dump(),
                policy_allowed=True,
            )

        # handoff_to_human
        note = decision.internalWorkNote.strip() or "Azure AI Foundry Agent recommended human support review."

        await self.sn.add_catalog_task_work_note(task_sys_id, f"{note}\nCorrelation ID: {correlation_id}")
        await self.repo.update_job_status(job_id, "escalated", failure_reason=decision.reason)

        await self.audit.write_event(
            job_id, task_sys_id, "foundry_agent", "human_handoff", "handoff",
            decision.reason, correlation_id, details=decision.model_dump(),
        )

        return AgentProcessResult(
            status="escalated",
            decision="human_handoff",
            incident_sys_id=task_sys_id,
            job_id=job_id,
            correlation_id=correlation_id,
            reason=decision.reason,
            internal_work_note_added=True,
            agent_decision=decision.model_dump(),
            policy_allowed=True,
        )

    async def _ensure_job(
        self,
        *,
        task_sys_id: str,
        job_id: str | None,
        correlation_id: str,
    ):
        job = await self.repo.get_job(job_id) if job_id else None

        if not job:
            job = await self.repo.find_active_job_by_incident(task_sys_id)

        if not job:
            job = await self.repo.create_job(
                incident_sys_id=task_sys_id,
                source="foundry_agent_dl_api",
                correlation_id=correlation_id,
                status="processing",
            )
        else:
            await self.repo.update_job_status(str(job.id), "processing")

        return job
