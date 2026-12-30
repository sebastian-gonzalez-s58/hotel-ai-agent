# Guest service menu header

Set SERVICE_MENU_HOTEL_HEADER=true on the agent to use the hotel name supplied by the backend for the interactive services menu. By default the menu keeps its localized title. An empty, placeholder or oversized name also uses the localized title.

The hotel name stays in its original language. The greeting, options, service identifiers and routing are unchanged. The review covers the configuration, planner and localization source snapshots. No model instruction, tool or behavior fixture changed. Tests in tests/test_service_menu_header.py cover English, Spanish, both menu layouts and fallback behavior.
