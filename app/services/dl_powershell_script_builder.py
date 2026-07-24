from __future__ import annotations

from typing import Any


def _ps_string(value: Any) -> str:
    """Safely embed a value inside a PowerShell single-quoted string literal."""
    return "'" + str(value or "").replace("'", "''") + "'"


def _ps_array(values: list[Any]) -> str:
    cleaned = [str(v) for v in (values or []) if str(v).strip()]
    if not cleaned:
        return "@()"
    return "@(" + ", ".join(_ps_string(v) for v in cleaned) + ")"


def build_create_dl_powershell_script(dl_request: dict[str, Any]) -> str:
    """
    Renders the exact Exchange Online PowerShell that Automation-Runbooks'
    Create-DistributionList runbook runs for this DL request.

    Built from the same dl_request fields AutomationRunbookClient sends to the
    Runbook webhook, so this preview can never drift from what actually runs.
    This is for human review only - it is not executed by the backend.
    """
    display_name = str(dl_request.get("display_name") or "")
    mail_nickname = str(dl_request.get("mail_nickname") or "")
    justification = str(dl_request.get("justification") or "")
    owners = [str(o) for o in (dl_request.get("owners") or []) if str(o).strip()]
    members = [str(m) for m in (dl_request.get("members") or []) if str(m).strip()]
    require_sender_auth = not bool(dl_request.get("allow_external_senders"))

    lines: list[str] = ["New-DistributionGroup `"]
    lines.append(f"    -Name {_ps_string(display_name)} `")
    lines.append(f"    -Alias {_ps_string(mail_nickname)} `")
    lines.append("    -Type 'Distribution' `")
    if owners:
        lines.append(f"    -ManagedBy {_ps_array(owners)} `")
    lines.append(f"    -Notes {_ps_string(justification)}")
    lines.append("")

    if members:
        for member in members:
            lines.append(f"Add-DistributionGroupMember -Identity {_ps_string(mail_nickname)} -Member {_ps_string(member)}")
    else:
        lines.append("# No members specified at creation time.")
    lines.append("")

    lines.append(
        f"Set-DistributionGroup -Identity {_ps_string(mail_nickname)} "
        f"-RequireSenderAuthenticationEnabled ${'true' if require_sender_auth else 'false'}"
    )

    return "\n".join(lines)
