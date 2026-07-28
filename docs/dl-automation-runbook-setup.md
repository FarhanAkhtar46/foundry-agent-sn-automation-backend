# Setting up the DL creation Azure Automation Runbook

This is the 4th piece of the DL creation automation flow, and the only one that
lives entirely in Azure rather than in a git repo:

```
ServiceNow Catalog Task -> Backend -> Service Bus -> Function Worker -> Foundry Agent
   -> Backend posts approval work note (with the PowerShell preview) -> Human approves
   -> Backend (DLFulfillmentService.initiate_dl_creation) fires the Automation
      Runbook webhook (fire-and-forget) -> [YOU ARE HERE] Runbook runs
      New-DistributionGroup / Add-DistributionGroupMember against Exchange Online
   -> Runbook POSTs the result back to the backend's /api/automation/dl-callback
   -> Backend closes the catalog task and writes audit logs
```

The backend already has both ends of this contract implemented:
- `app/services/automation_runbook_client.py` fires the trigger webhook.
- `app/routes/automation_callback.py` receives the result.

The only missing piece is the Runbook resource itself in Azure. The script to
use is `runbooks/Create-DistributionList.ps1` in this repo.

## Auth model: certificate app-only auth in the CDX tenant (not managed identity)

The originally-planned approach was `Connect-ExchangeOnline -ManagedIdentity`,
using the Automation Account's system-assigned managed identity. That doesn't
work in this environment: the Automation Account lives in the **NATHCORP**
Azure subscription, but Exchange Online for this org lives in the **CDX**
tenant (`M365B869708.onmicrosoft.com`). A managed identity is scoped to the
tenant that issued it and cannot authenticate against Exchange Online in a
different tenant - and the operator doesn't have the Exchange/Entra admin
rights in NATHCORP needed to work around that.

Instead, this setup uses **certificate-based app-only auth against an App
Registration created directly in the CDX tenant**, where the operator already
has M365 admin / Entra ID access (App Registrations are an Entra ID feature,
free and independent of any Azure subscription). The certificate's private
key is stored in the Automation Account's own Certificates store so the
runbook (running in NATHCORP) can present it when connecting to Exchange
Online in CDX - the trust relationship is entirely between the certificate/App
Registration and Exchange Online, not between the two Azure tenants.

## 1. Create (or reuse) an Automation Account

Azure Portal (NATHCORP) -> Automation Accounts -> Create. A system-assigned
managed identity is not needed for this auth path, but it's harmless to leave
enabled if already on.

## 2. Import the Exchange Online module

Automation Account -> Modules -> Browse gallery -> search
`ExchangeOnlineManagement` -> Import. Use a PowerShell 7.2 runtime runbook (not
5.1) since the modern `ExchangeOnlineManagement` module needs it.

## 3. Create the App Registration in the CDX tenant

Portal.azure.com, signed in as `admin@M365B869708.onmicrosoft.com` (CDX) ->
Microsoft Entra ID -> App registrations -> + New registration:

- Name: `dl-automation-exo`
- Supported account types: Accounts in this organizational directory only
- Redirect URI: leave blank

Copy and save the **Application (client) ID** and **Object ID** from the
Overview page - both needed below.

## 4. Create a self-signed certificate and upload/store it

On your local machine:

```powershell
$cert = New-SelfSignedCertificate `
    -Subject "CN=dl-automation-exo" `
    -CertStoreLocation "Cert:\CurrentUser\My" `
    -KeyExportPolicy Exportable `
    -KeySpec Signature `
    -KeyLength 2048 `
    -KeyAlgorithm RSA `
    -HashAlgorithm SHA256 `
    -NotAfter (Get-Date).AddYears(2)

Export-Certificate -Cert $cert -FilePath "$env:TEMP\dl-automation-exo.cer"

$pwd = ConvertTo-SecureString -String "<pick-a-strong-temp-password>" -Force -AsPlainText
Export-PfxCertificate -Cert $cert -FilePath "$env:TEMP\dl-automation-exo.pfx" -Password $pwd

Write-Host "Thumbprint: $($cert.Thumbprint)"
```

Treat the `.pfx` and its password as secrets - delete both from `$env:TEMP`
once uploaded/imported in the next two steps, and don't commit them anywhere.

Upload the **public** cert (`.cer`) to the App Registration: `dl-automation-exo`
-> Certificates & secrets -> Certificates tab -> Upload certificate.

Import the **full** cert with private key (`.pfx`) into this Automation
Account: Automation Account -> Shared Resources -> Certificates -> + Add a
certificate -> Name **`ExoCertificate`** (must match exactly - the runbook
loads it via `Get-AutomationCertificate -Name "ExoCertificate"`) -> upload the
`.pfx` -> enter the export password.

## 5. Grant Exchange Online API permission

App registrations -> `dl-automation-exo` -> API permissions -> + Add a
permission -> APIs my organization uses -> search "Office 365 Exchange
Online" -> Application permissions -> check `Exchange.ManageAsApp` -> Add
permissions -> **Grant admin consent for M365B869708** -> confirm. The
permission must show a green "Granted" status before continuing.

## 6. Register the app in Exchange Online and assign the role

From Exchange Online PowerShell, connected as a CDX admin (one-time setup):

```powershell
Connect-ExchangeOnline -UserPrincipalName "admin@M365B869708.onmicrosoft.com"

$AppId = "<Application (client) ID from step 3>"
$ObjId = "<Object ID from step 3>"

New-ServicePrincipal -AppId $AppId -ObjectId $ObjId -DisplayName "dl-automation-exo"

New-ManagementRoleAssignment -App $ObjId -Role "Distribution Groups"

Get-ManagementRoleAssignment -App $ObjId | Select-Object Name, Role

Disconnect-ExchangeOnline -Confirm:$false
```

## 7. Create Automation Account variables

Automation Account -> Shared Resources -> Variables -> add:

| Name | Type | Value |
|---|---|---|
| `BackendBaseUrl` | String | For local testing: your VS Code dev tunnel URL (NOT `http://localhost:8000` - the Runbook runs in Azure's cloud sandbox, it can't reach your machine's localhost). For production: your deployed backend URL. |
| `DlCallbackApiKey` | String, **Encrypted** | Must match the backend's `AUTOMATION_RUNBOOK_CALLBACK_API_KEY` env var. |
| `ExchangeOrganization` | String | CDX tenant domain: `M365B869708.onmicrosoft.com` |
| `ExoAppId` | String | Application (client) ID from step 3 |

(No `ExoCertThumbprint` variable is needed - the runbook loads the certificate
object directly from the Automation Account's Certificates store by name.)

## 8. Create the Runbook

Automation Account -> Runbooks -> Create -> PowerShell, Runtime version 7.2.
Paste the contents of `runbooks/Create-DistributionList.ps1`. Publish it.

## 9. Add a Webhook

Open the published runbook -> Webhooks -> Add Webhook. Copy the URL **immediately**
(Azure only shows it once). This is your `AUTOMATION_RUNBOOK_WEBHOOK_URL`.

## 10. Wire it into the backend

In `.env`:

```
AUTOMATION_RUNBOOK_ENABLED=true
AUTOMATION_RUNBOOK_WEBHOOK_URL=<the webhook URL from step 9>
AUTOMATION_RUNBOOK_CALLBACK_API_KEY=<same value as the DlCallbackApiKey Automation variable>
```

Restart the backend after changing `.env`.

## Testing without touching real Exchange Online

Before pointing this at production, you can validate the wiring alone: temporarily
replace the body of `Create-DistributionList.ps1` with just the callback call
(skip `Connect-ExchangeOnline`/`New-DistributionGroup`, hardcode a fake
`$smtpAddress`) to confirm the webhook trigger -> runbook -> callback loop
completes and the catalog task closes correctly, then swap back to the real
script once that round-trip is confirmed.
