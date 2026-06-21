from pydantic import BaseModel


class IdentityResult(BaseModel):
    matched: bool
    status: str
    reason: str
    authenticated_user_upn: str | None = None
    caller_upn: str | None = None


class IdentityVerifier:
    @staticmethod
    def _caller_upn(caller: dict | None) -> str | None:
        caller = caller or {}
        for key in ("email", "user_name", "userPrincipalName", "u_upn", "upn"):
            value = caller.get(key)
            if value:
                return str(value).strip()
        return None

    def verify_requester_identity(self, authenticated_user_upn: str | None, caller: dict | None) -> IdentityResult:
        caller_upn = self._caller_upn(caller)
        if not authenticated_user_upn:
            return IdentityResult(
                matched=False,
                status="not_available",
                reason="authenticated_user_upn_not_available",
                caller_upn=caller_upn,
            )
        if not caller_upn:
            return IdentityResult(
                matched=False,
                status="not_available",
                reason="caller_upn_not_available",
                authenticated_user_upn=authenticated_user_upn,
            )
        matched = authenticated_user_upn.strip().lower() == caller_upn.strip().lower()
        return IdentityResult(
            matched=matched,
            status="matched" if matched else "mismatch",
            reason="identity_matched" if matched else "authenticated_user_does_not_match_caller",
            authenticated_user_upn=authenticated_user_upn,
            caller_upn=caller_upn,
        )
