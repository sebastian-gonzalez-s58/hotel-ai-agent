# Service transition review

A reply may have a service code that conflicts with the current capture. Check for a matching task, visit or pending service before letting the previous web flow consume the message. Explicit independent requests use their named service. Unbound decisions require clarification. Web order and booking amendments also check service identity before using a focused task.

Only planner dependencies in PR-001 changed. The model prompts, tool contracts, guest confirmation requirements and capture forms remain unchanged. The backend validates web drafts before forwarding context.

The offline tests in tests/test_service_transitions.py replay model decisions with synthetic data. They verify planned tool choices, current-message evidence, unrelated service changes, active staff questions and ambiguous replies. They execute no hotel operations. This document records the implementation review only.
