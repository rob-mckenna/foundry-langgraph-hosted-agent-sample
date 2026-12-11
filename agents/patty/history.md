# Patty — History

## Project Context
- **Project:** foundry-langgraph-hosted-agent-sample
- **User:** Rob McKenna
- **Stack:** Python, LangGraph, Docker, Microsoft Foundry, Azure
- **Purpose:** Demo for health/life sciences payor use case showing LangGraph agent standalone vs. MS Foundry hosted

## Learnings
- Built the shared `src\claims_agent\` package with deterministic claims, member, and benefit tools plus a LangGraph `StateGraph` tool-calling loop.
- Added the standalone FastAPI `/chat` host with `MemorySaver`, the Microsoft Foundry `ResponsesHostServer` host, Docker assets, tests, and supporting deployment files for the demo.
- 2026-06-13T02:44:48-04:00: Expanded the shared claims package with member claim search and prior authorization status tools backed by deterministic sample data.
- 2026-06-13T02:44:48-04:00: Added standalone chat history retrieval that rehydrates a thread from LangGraph memory and returns only user/assistant messages for frontend rendering.
- 2026-06-13T02:44:48-04:00: Added Azure deployment automation for both hosting models with Container Apps scripts, Foundry azd/Bicep provisioning, managed identity, and RBAC.
- 2026-11-30T04:02:05.771-05:00: Removed the retired infra/terraform implementation and made deployment manual-only, gating every deploy step on production OIDC secrets so unconfigured forks skip cleanly.
- 2026-12-02T04:42:06.874-05:00: Configured the Foundry project Application Insights connection for project-managed identity with Monitoring Metrics Publisher and disabled local authentication; the pinned Bicep schema requires a narrow authType any() workaround.
