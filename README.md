# ServiceNow Foundry Agent Automation Backend

FastAPI + MCP-compatible backend that lets an Azure AI Foundry Hosted Agent
automate ServiceNow work end-to-end. Two automation paths are supported:

1. **Incident automation** — password resets, profile updates, and
   KB-article-driven resolution for eligible ServiceNow incidents.
2. **DL creation catalog task automation** — fully automated creation of a
   classic Exchange Online Distribution List from a ServiceNow catalog task,
   gated on human approval before anything is created.

Both paths share the same backend: policy engine, audit trail, Service Bus
job queue, and MCP/hosted-agent tool surface.

## What this backend does

**Incident automation**

- Receives ServiceNow new-incident and incident-comment webhooks.
- Deduplicates automation jobs.
- Queues jobs to Azure Service Bus when enabled.
- Searches/classifies ServiceNow KB articles.
- Performs eligible Microsoft Entra ID password reset/profile update through
  Microsoft Graph.
- Never returns or logs temporary passwords.

**DL creation catalog task automation**

- Receives ServiceNow catalog task (`sc_task`) webhooks carrying a
  Distribution List request (name, owners, members, external-sender
  setting) and catalog task comment webhooks used to detect human approval.
- Normalizes and policy-checks the DL request (blocked name keywords, member
  count limits, structural validation) before anything is proposed.
- Drafts a ServiceNow work note proposing the DL for human approval — no DL
  is created until a human replies "approve" on the task.
- On approval, triggers an Azure Automation Runbook that runs
  `New-DistributionGroup` / `Add-DistributionGroupMember` against Exchange
  Online (a true classic distribution list, not a Microsoft 365/Graph
  group — Graph cannot create these).
- Because Azure Automation Runbook webhooks are fire-and-forget, the actual
  result comes back later via a dedicated callback endpoint, which closes
  the catalog task and records the final outcome.

**Shared**

- Exposes a remote MCP-compatible `/mcp` JSON-RPC endpoint for both paths.
- Exposes generic hosted-agent tool endpoints under `/api/agent/*`
  (incident) and `/api/agent/dl/*` (DL creation) that the Foundry Hosted
  Agent calls directly.
- Applies backend policy checks before any ServiceNow, Microsoft Graph, or
  Automation Runbook action — the backend is always the final trust
  boundary, never the agent.
- Writes job, policy, KB, and audit records for every action taken.

## Local setup

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -e ".[dev]"
copy .env.example .env
uvicorn app.main:app --reload
```

## Test

```powershell
pytest -q
pytest --cov=app
```

## Required environment variables

See `.env.example`. It covers ServiceNow auth, Service Bus (separate queues
for incidents and DL creation jobs), Microsoft Graph, the Foundry Hosted
Agent invocation settings, and the Azure Automation Runbook settings used by
the DL creation path (webhook URL, timeout, callback API key).

Some internal route prefixes and variable names (`/api/cowork/*`,
`COWORK_API_KEY`, `cowork.db`) are retained from this project's original
naming and are unrelated to the Foundry Agent branding — they are plumbing,
not product surface.

For local/dev, keep:

```env
SERVICE_BUS_ENABLED=false
GRAPH_ENABLED=false
AUTOMATION_RUNBOOK_ENABLED=false
DATABASE_URL=sqlite+aiosqlite:///./cowork.db
```

For Azure, set `DATABASE_URL`, ServiceNow credentials, Graph settings,
Service Bus settings, and Automation Runbook settings in App Service/Function
App configuration or Key Vault references.

## REST examples

Health:

```bash
curl http://localhost:8000/health
```

Incident webhook:

```bash
curl -X POST http://localhost:8000/api/servicenow/webhook/incidents ^
  -H "Content-Type: application/json" ^
  -H "x-api-key: local-test-key" ^
  -d "{\"sys_id\":\"inc-1\",\"number\":\"INC0010001\",\"state\":\"New\",\"category\":\"access\",\"priority\":\"3\",\"short_description\":\"forgot password\"}"
```

Incident analyze:

```bash
curl -X POST http://localhost:8000/api/cowork/incidents/analyze ^
  -H "Content-Type: application/json" ^
  -H "x-api-key: local-test-key" ^
  -d "{\"incident_sys_id\":\"inc-1\",\"authenticated_user_upn\":\"user@contoso.com\"}"
```

DL creation catalog task webhook (fired by the ServiceNow Business Rule on
the DL request catalog task):

```bash
curl -X POST http://localhost:8000/api/servicenow/webhook/catalog-tasks ^
  -H "Content-Type: application/json" ^
  -H "x-api-key: local-test-key" ^
  -d "{\"sys_id\":\"task-1\",\"number\":\"SCTASK0010001\",\"state\":\"Open\",\"dlRequest\":{\"display_name\":\"IT-Support-DL\",\"mail_nickname\":\"it-support-dl\",\"owners\":\"jane@example.com\",\"members\":\"a@example.com,b@example.com\",\"allow_external_senders\":\"false\",\"justification\":\"Team alias\"}}"
```

DL creation approval-comment webhook (fired when a human comments on the
catalog task; the backend regex-detects approve/reject keywords):

```bash
curl -X POST http://localhost:8000/api/servicenow/webhook/catalog-task-comments ^
  -H "Content-Type: application/json" ^
  -H "x-api-key: local-test-key" ^
  -d "{\"sys_id\":\"task-1\",\"comment\":\"approve\"}"
```

Azure Automation Runbook callback (called by the runbook itself, not by
ServiceNow or the agent, using a separate callback API key):

```bash
curl -X POST http://localhost:8000/api/automation/dl-callback ^
  -H "Content-Type: application/json" ^
  -H "x-api-key: local-test-runbook-key" ^
  -d "{\"job_id\":\"job-1\",\"task_sys_id\":\"task-1\",\"correlation_id\":\"corr-1\",\"status\":\"success\",\"group_smtp_address\":\"it-support-dl@example.com\"}"
```

MCP initialize:

```bash
curl -X POST http://localhost:8000/mcp ^
  -H "Content-Type: application/json" ^
  -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":{}}"
```

List MCP tools:

```bash
curl -X POST http://localhost:8000/mcp ^
  -H "Content-Type: application/json" ^
  -d "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/list\",\"params\":{}}"
```

## DL creation approval flow

The DL creation path is deliberately two-round, so nothing is created in
Exchange Online without a human in the loop:

1. **Round 1 — propose.** The DL catalog webhook resolves owner/member
   display names (as submitted through the ServiceNow catalog form, e.g.
   "Farhan Akhtar") into emails via a ServiceNow `sys_user` lookup
   (`app/services/dl_identity_resolver.py`), since Exchange Online's
   `-ManagedBy`/`Add-DistributionGroupMember` need a resolvable identity, not
   a display name. Anything already shaped like an email is passed through
   unchanged; anything that can't be resolved is left as-is and flagged. The
   Foundry Hosted Agent then calls `getCatalogTaskContext` →
   `validateDLAction` → `executeDLAction` with `post_dl_approval_work_note`.
   The backend policy-checks the DL request (blocked keywords, member
   limits, structural validity) and, if it passes, posts a ServiceNow work
   note describing the proposed DL for a human approver, with a warning
   block listing any owners/members that couldn't be resolved to an email.
   The work note also includes the exact Exchange Online PowerShell
   (`New-DistributionGroup` / `Add-DistributionGroupMember` /
   `Set-DistributionGroup`) that will run if approved, rendered by
   `app/services/dl_powershell_script_builder.py` from the same (already
   email-resolved) `dl_request` fields sent to the Runbook — so the preview
   can't drift from what executes.
2. **Human approval.** A person replies on the catalog task (e.g.
   "approve"). The `catalog-task-comments` webhook detects this and marks
   the job `awaiting_approval` → confirmed.
3. **Round 2 — execute.** The agent is re-invoked with
   `approvalConfirmed: true`, calls `executeDLAction` with
   `create_distribution_list`, and the backend triggers the Azure Automation
   Runbook (`app/services/automation_runbook_client.py`, fire-and-forget
   webhook call). The Runbook itself is an Azure resource, not part of this
   repo — see `runbooks/Create-DistributionList.ps1` and
   `docs/dl-automation-runbook-setup.md` for the script and setup steps.
4. **Async result.** The runbook calls back `POST
   /api/automation/dl-callback` with the outcome. The backend closes the
   catalog task and records the DL's SMTP address on success, or marks the
   job failed and leaves the task open for manual follow-up on failure.

## MCP / hosted-agent tools

Exposed via `/mcp` (`tools/list`) and the underlying `/api/agent/*` and
`/api/agent/dl/*` REST endpoints:

- `analyze_incident`
- `run_incident_automation`
- `get_automation_job_status`
- `analyze_catalog_task`
- `run_dl_creation_automation`
- `get_dl_automation_job_status`

## Safety model

The Foundry Hosted Agent should mainly call the tools listed above. The
backend remains the final trust boundary for identity, policy, VIP/admin/
security exclusions, KB safety classification, DL name/member policy checks,
Graph actions, and Automation Runbook execution — the agent proposes, the
backend decides.
