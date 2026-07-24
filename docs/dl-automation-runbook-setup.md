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

## 1. Create (or reuse) an Automation Account

Azure Portal -> Automation Accounts -> Create. Enable **system-assigned managed
identity** under Identity (this avoids managing a certificate for Exchange Online
auth).

## 2. Import the Exchange Online module

Automation Account -> Modules -> Browse gallery -> search
`ExchangeOnlineManagement` -> Import. Use a PowerShell 7.2 runtime runbook (not
5.1) since the modern `ExchangeOnlineManagement` module needs it.

## 3. Grant the managed identity Exchange Online access

In Exchange Online, assign the Automation Account's managed identity a role
scoped to distribution groups (don't grant full Exchange admin). From
Exchange Online PowerShell (as a real admin, one-time setup):

```powershell
Connect-ExchangeOnline -Organization "yourtenant.onmicrosoft.com"

# Get the Automation Account's managed identity object ID from
# Azure Portal > Automation Account > Identity > Object (principal) ID
New-ServicePrincipal -AppId "<managed-identity-client-id>" -ObjectId "<managed-identity-object-id>" -DisplayName "dl-automation-runbook"

New-ManagementRoleAssignment -App "<managed-identity-object-id>" -Role "Distribution Groups"
```

## 4. Create Automation Account variables

Automation Account -> Shared Resources -> Variables -> add:

| Name | Type | Value |
|---|---|---|
| `BackendBaseUrl` | String | For local testing: your VS Code dev tunnel URL (NOT `http://localhost:8000` - the Runbook runs in Azure's cloud sandbox, it can't reach your machine's localhost). For production: your deployed backend URL. |
| `DlCallbackApiKey` | String, **Encrypted** | Must match the backend's `AUTOMATION_RUNBOOK_CALLBACK_API_KEY` env var. |
| `ExchangeOrganization` | String | e.g. `yourtenant.onmicrosoft.com` |

## 5. Create the Runbook

Automation Account -> Runbooks -> Create -> PowerShell, Runtime version 7.2.
Paste the contents of `runbooks/Create-DistributionList.ps1`. Publish it.

## 6. Add a Webhook

Open the published runbook -> Webhooks -> Add Webhook. Copy the URL **immediately**
(Azure only shows it once). This is your `AUTOMATION_RUNBOOK_WEBHOOK_URL`.

## 7. Wire it into the backend

In `.env`:

```
AUTOMATION_RUNBOOK_ENABLED=true
AUTOMATION_RUNBOOK_WEBHOOK_URL=<the webhook URL from step 6>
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
