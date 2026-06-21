# Backend update for Hosted Foundry Agent orchestration

This backend build exposes generic tools for the hosted agent:

- `GET /api/agent/context/{incident_sys_id}` → `getIncidentContext`
- `GET /api/agent/context/by-number/{incident_number}` → `getIncidentContextByNumber`
- `POST /api/agent/knowledge/options` → `getKnowledgeOptions` / `searchAndClassifyKB`
- `POST /api/agent/actions/validate` → `validateAction`
- `POST /api/agent/actions/execute` → `executeAction`
- `POST /api/agent/policy/validate` remains for backward compatibility.
- `POST /api/agent/jobs/process` remains for optional backend-controlled mode.

The preferred production flow is:

`ServiceNow → Backend webhook → Service Bus → Azure Function → Hosted Agent /invocations with incident_sys_id → Hosted Agent calls backend tools → Backend executes ServiceNow/Graph action → Audit stored`

## Important

The zip intentionally excludes `.env`, `.git`, `.venv`, `__pycache__`, and `cowork.db`.
Use `.env.example` or App Service settings for configuration.

## Required App Service settings

```env
COWORK_API_KEY=<your-api-key>
SERVICENOW_INSTANCE_URL=<your-instance-url>
SERVICENOW_AUTH_MODE=basic
SERVICENOW_USERNAME=<username>
SERVICENOW_PASSWORD=<password>
SERVICE_BUS_ENABLED=true
SERVICE_BUS_CONNECTION_STRING=<service-bus-connection-string>
SERVICE_BUS_QUEUE_NAME=incident-automation-jobs
GRAPH_ENABLED=true
GRAPH_TENANT_ID=<tenant-id>
GRAPH_CLIENT_ID=<app-client-id>
GRAPH_CLIENT_SECRET=<client-secret>
```

For optional backend-controlled `/api/agent/jobs/process` mode:

```env
FOUNDRY_AGENT_ENABLED=true
FOUNDRY_AGENT_INVOCATIONS_URL=<hosted-agent-invocations-url>
FOUNDRY_AGENT_AUTH_MODE=aad
FOUNDRY_AGENT_TOKEN_SCOPE=https://ai.azure.com/.default
```

## Verification

```bash
python -m py_compile $(find app -name '*.py')
uvicorn app.main:app --host 0.0.0.0 --port 8000
curl -i http://localhost:8000/health
curl -i http://localhost:8000/docs
```

Then verify these paths appear in Swagger UI:

- `/api/agent/context/{incident_sys_id}`
- `/api/agent/knowledge/options`
- `/api/agent/actions/validate`
- `/api/agent/actions/execute`
