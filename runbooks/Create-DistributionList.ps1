<#
.SYNOPSIS
    Azure Automation Runbook: creates an Exchange Online distribution list on
    behalf of the ServiceNow DL creation catalog task automation flow.

.DESCRIPTION
    Triggered by AutomationRunbookClient.trigger_create_distribution_list
    (app/services/automation_runbook_client.py) via an Azure Automation Webhook.
    That call is fire-and-forget - this runbook is the only place the actual
    Exchange Online result is produced, so it MUST call back to
    POST {BackendBaseUrl}/api/automation/dl-callback when done, success or fail.

    Expected webhook request body (JSON), matching the trigger's payload exactly:
    {
      "job_id": "...",
      "task_sys_id": "...",
      "display_name": "...",
      "mail_nickname": "...",
      "description": "...",
      "owners": ["..."],
      "members": ["..."],
      "allow_external_senders": false,
      "correlation_id": "...",
      "powershell_preview": "..."   # informational only, not used by this script
    }

.NOTES
    Auth: certificate-based app-only auth (Connect-ExchangeOnline -AppId
    -Certificate), NOT managed identity. The Automation Account's managed
    identity can't be used here because it lives in the NATHCORP tenant and
    Exchange Online for this org lives in the CDX tenant
    (M365B869708.onmicrosoft.com) - a managed identity cannot authenticate
    cross-tenant, and the operator does not have Exchange/Entra admin rights
    in NATHCORP to work around it. Instead, an App Registration
    ("dl-automation-exo") was created directly in the CDX tenant (Entra ID is
    free/independent of Azure subscriptions, and the operator is an M365
    admin there), authenticated with a self-signed certificate uploaded to
    that App Registration and granted the Exchange.ManageAsApp application
    permission plus an Exchange "Distribution Groups" management role. The
    certificate's .pfx is imported into this Automation Account's own
    Certificates store (Shared Resources > Certificates) so the runbook can
    load it at runtime via Get-AutomationCertificate - see
    docs/dl-automation-runbook-setup.md for the full setup (Path B).

    Required Automation Account variables (create under Automation Account >
    Shared Resources > Variables):
      - BackendBaseUrl        (String)  e.g. https://<your-dev-tunnel-or-prod-host>
      - DlCallbackApiKey      (String, Encrypted) must match backend's
                               AUTOMATION_RUNBOOK_CALLBACK_API_KEY
      - ExchangeOrganization  (String)  CDX tenant domain,
                               e.g. M365B869708.onmicrosoft.com
      - ExoAppId              (String)  Application (client) ID of the
                               "dl-automation-exo" App Registration in CDX

    Required Automation Account certificate (create under Automation Account >
    Shared Resources > Certificates):
      - ExoCertificate        the dl-automation-exo .pfx (see setup doc)

    Required module: ExchangeOnlineManagement (import into the Automation
    Account's Modules gallery before publishing this runbook).
#>

param(
    [Parameter(Mandatory = $true)]
    [object]$WebhookData
)

$ErrorActionPreference = "Stop"

function Send-DLCallback {
    param(
        [string]$BackendBaseUrl,
        [string]$CallbackApiKey,
        [string]$JobId,
        [string]$TaskSysId,
        [string]$CorrelationId,
        [string]$Status,
        [string]$GroupSmtpAddress,
        [string]$ErrorMessage
    )

    $body = @{
        job_id            = $JobId
        task_sys_id       = $TaskSysId
        correlation_id    = $CorrelationId
        status            = $Status
        group_smtp_address = $GroupSmtpAddress
        error             = $ErrorMessage
    } | ConvertTo-Json

    Invoke-RestMethod `
        -Method Post `
        -Uri "$BackendBaseUrl/api/automation/dl-callback" `
        -Headers @{ "x-api-key" = $CallbackApiKey; "Content-Type" = "application/json" } `
        -Body $body | Out-Null
}

$backendBaseUrl = Get-AutomationVariable -Name "BackendBaseUrl"
$callbackApiKey = Get-AutomationVariable -Name "DlCallbackApiKey"
$exchangeOrg = Get-AutomationVariable -Name "ExchangeOrganization"
$exoAppId = Get-AutomationVariable -Name "ExoAppId"
$exoCert = Get-AutomationCertificate -Name "ExoCertificate"

$payload = $WebhookData.RequestBody | ConvertFrom-Json

$jobId = $payload.job_id
$taskSysId = $payload.task_sys_id
$correlationId = $payload.correlation_id
$displayName = $payload.display_name
$mailNickname = $payload.mail_nickname
$description = $payload.description
$owners = @($payload.owners)
$members = @($payload.members)
$requireSenderAuth = -not [bool]$payload.allow_external_senders

try {
    Connect-ExchangeOnline `
        -AppId $exoAppId `
        -Certificate $exoCert `
        -Organization $exchangeOrg `
        -ShowBanner:$false

    $newGroupParams = @{
        Name  = $displayName
        Alias = $mailNickname
        Type  = "Distribution"
        Notes = $description
    }
    if ($owners.Count -gt 0) {
        $newGroupParams["ManagedBy"] = $owners
    }

    New-DistributionGroup @newGroupParams | Out-Null

    foreach ($member in $members) {
        if ($member) {
            Add-DistributionGroupMember -Identity $mailNickname -Member $member
        }
    }

    Set-DistributionGroup -Identity $mailNickname -RequireSenderAuthenticationEnabled $requireSenderAuth

    $group = Get-DistributionGroup -Identity $mailNickname
    $smtpAddress = $group.PrimarySmtpAddress.ToString()

    Disconnect-ExchangeOnline -Confirm:$false

    Send-DLCallback `
        -BackendBaseUrl $backendBaseUrl `
        -CallbackApiKey $callbackApiKey `
        -JobId $jobId `
        -TaskSysId $taskSysId `
        -CorrelationId $correlationId `
        -Status "success" `
        -GroupSmtpAddress $smtpAddress `
        -ErrorMessage $null
}
catch {
    $errorMessage = $_.Exception.Message

    try { Disconnect-ExchangeOnline -Confirm:$false -ErrorAction SilentlyContinue } catch {}

    Send-DLCallback `
        -BackendBaseUrl $backendBaseUrl `
        -CallbackApiKey $callbackApiKey `
        -JobId $jobId `
        -TaskSysId $taskSysId `
        -CorrelationId $correlationId `
        -Status "failed" `
        -GroupSmtpAddress $null `
        -ErrorMessage $errorMessage

    throw
}
