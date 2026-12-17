# Sandbox guest messages

Local review of the prompt contract for numeric references. The existing snapshot predates the
maintenance visit capability on sandbox. Its update tool, visit evidence and scheduling fields
account for the repair and SC-020 schema differences. For all 17 changed hotel scope examples,
only lastAssistantMessage changed. No tool policy or prompt instruction was relaxed.

Review covers the current and historical reference matchers, language variants, message
presentation and related expected outputs. Unknown explicit numbers must not select an
unrelated operation. See tests/test_guest_folios.py and the existing maintenance, service
start, booking, order, FAQ and notification suites. The snapshot checks textual changes only.
