from app.config import settings
from app.services.audit_service import AuditService
from app.services.exceptions import ExternalServiceDisabledError
from app.services.identity_verifier import IdentityVerifier
from app.services.policy_engine import PolicyEngine
from app.utils.sanitization import sanitize_error
from app.utils.security import generate_temporary_password


class PasswordResetService:
    def __init__(self, servicenow_client, graph_client, repo, audit_service: AuditService) -> None:
        self.sn = servicenow_client
        self.graph = graph_client
        self.repo = repo
        self.audit = audit_service
        self.identity = IdentityVerifier()
        self.policy = PolicyEngine()

    async def handle_password_reset(
        self,
        job_id: str,
        incident: dict,
        caller: dict,
        correlation_id: str,
        authenticated_user_upn: str | None = None,
    ) -> dict:
        incident_id = incident.get("sys_id") or incident.get("incident_sys_id")
        target_upn = caller.get("email") or caller.get("userPrincipalName") or caller.get("user_name")
        identity_result = self.identity.verify_requester_identity(authenticated_user_upn, caller)
        privileged = await self.graph.check_privileged_account(target_upn) if target_upn else {"is_privileged": True}
        policy = self.policy.evaluate(
            incident,
            caller=caller,
            action="password_reset",
            authenticated_user_upn=authenticated_user_upn,
            privileged_result=privileged,
            strict_identity=True,
        )
        if not identity_result.matched or not policy.allowed:
            reason = identity_result.reason if not identity_result.matched else policy.reason
            await self.sn.add_work_note(incident_id, self._blocked_note(reason, correlation_id))
            await self.repo.update_job_status(job_id, "escalated", failure_reason=reason)
            await self.audit.write_event(job_id, incident_id, "password_reset_service", "password_reset", "deny", reason, correlation_id, requester_upn=authenticated_user_upn, target_upn=target_upn, policy_result=policy.model_dump())
            return {"status": "escalated", "reason": reason, "password_returned": False}

        temp_password = generate_temporary_password()
        try:
            await self.graph.reset_password(target_upn, temp_password, force_change_next_sign_in=True)
        finally:
            temp_password = None
        try:
            await self.sn.add_work_note(incident_id, self._success_internal_note(target_upn, correlation_id))
            await self.sn.add_customer_comment(incident_id, self._success_customer_comment(caller.get("name") or caller.get("displayName") or "there"))
            await self.sn.resolve_incident(
                incident_id,
                settings.SERVICENOW_RESOLUTION_CODE_AUTOMATION_PASSWORD_RESET,
                "Password reset completed by Microsoft Copilot Cowork. Password was not stored in ticket or logs.",
            )
            await self.audit.write_event(job_id, incident_id, "password_reset_service", "password_reset", "approve", "completed", correlation_id, requester_upn=authenticated_user_upn, target_upn=target_upn, policy_result=policy.model_dump())
            await self.repo.update_job_status(job_id, "completed")
            return {"status": "completed", "password_returned": False, "final_state": settings.SERVICENOW_STATE_RESOLVED}
        except ExternalServiceDisabledError as exc:
            return await self._fail(job_id, incident_id, correlation_id, "graph_disabled", exc)
        except Exception as exc:
            return await self._fail(job_id, incident_id, correlation_id, "password_reset_failed", exc)

    async def _fail(self, job_id: str, incident_id: str, correlation_id: str, reason: str, exc: Exception) -> dict:
        safe_reason = sanitize_error(exc)
        try:
            await self.sn.add_work_note(incident_id, f"Microsoft Copilot Cowork could not complete password reset. Reason: {reason}. Correlation ID: {correlation_id}")
        except Exception:
            pass
        await self.repo.update_job_status(job_id, "failed", failure_reason=reason)
        await self.audit.write_event(job_id, incident_id, "password_reset_service", "password_reset", "error", reason, correlation_id, details={"error": safe_reason})
        return {"status": "failed", "reason": reason, "password_returned": False}

    @staticmethod
    def _blocked_note(reason: str, correlation_id: str) -> str:
        return f"Microsoft Copilot Cowork skipped automated password reset. Reason: {reason}. Action: human handoff. Correlation ID: {correlation_id}"

    @staticmethod
    def _success_internal_note(target_upn: str, correlation_id: str) -> str:
        return (
            "Microsoft Copilot Cowork completed automated password reset.\n"
            "Identity check: passed\n"
            "Policy check: passed\n"
            f"Target user: {target_upn}\n"
            "Privileged account check: passed\n"
            "Action: Microsoft Entra ID password reset with forceChangePasswordNextSignIn=true\n"
            "Temporary password stored in ticket/logs: no\n"
            f"Correlation ID: {correlation_id}"
        )

    @staticmethod
    def _success_customer_comment(caller_name: str) -> str:
        return (
            f"Hi {caller_name},\n\n"
            "Your password reset request has been completed. Please sign in using the approved password delivery method and change your password when prompted.\n\n"
            "For security reasons, password details are not stored in this ticket. If you still cannot sign in, please reopen this ticket or contact the service desk."
        )
