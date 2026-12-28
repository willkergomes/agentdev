---
skill_id: agentdev-streamlit-ui-audit
title: AgentDev Streamlit UI Audit
description: Visually inspect agentdev ui workspaces via Playwright and vision to verify 2D/3D Virtual Office rendering, sidebar GPU telemetry, loading overlay, and zero fragment resets.
task_types: [context, coverage-tests]
recommended_max_tier: 2
override_llm_chain: []
max_context_tokens: 32768
min_context_tokens: 8192
requires_vision: true
temperature: 0.2
---

# AgentDev Streamlit UI Audit

Audit the 6-workspace `agentdev ui` Streamlit control plane using Playwright screenshots and DOM checks.

## Workspace Focus
1. **Sidebar & GPU Card:** Verify `Local LLM / GPU` shows `ONLINE`/`OFFLINE`, `Runtime`, `Preset`, `VRAM`, `Swaps avoided`, and worker controls without clipping.
2. **Overview & Office (2D SVG):** Confirm cosmic role badges (`ARCH`, `DEV`, `QA`), tooltips, Playbook status pill, and `Fullscreen` toggle render cleanly without SVG clipping.
3. **Forms & 3D Demo Isolation:** Verify `Projects & Queue`, `Plan & Build`, `Logs & FinOps`, `Ecosystem -> Playbook Studio`, and `Virtual Office 3D (Demo)` do not reset user inputs or camera state during auto-refresh.
4. **Global Loading Lock:** Confirm mutation buttons activate `ui/loading.py` overlay and recover cleanly after completion.
