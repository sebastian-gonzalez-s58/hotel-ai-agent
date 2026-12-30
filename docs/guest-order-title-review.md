# Guest order titles

The configured offering name identifies menu and amendment links and orders in status replies. A missing offering leaves a neutral status message. Draft cancellation uses neutral localized copy. The localizer recognizes reviewed links in English and Spanish and protects the configured title for translation to other languages.

The four source snapshots cover order sessions, status replies, localization and message templates. Fourteen SC-009 replay snapshots differ only in the service heading in the prior conversation. Each uses the same offering name as the fixture, including its spelling. Scope instructions, actions, confirmation policy and tool schemas are unchanged.

The offline tests in tests/test_guest_order_titles.py check renamed offerings, language selection, exact session links, translation protection and buttons for historical orders. This records the implementation review only.
