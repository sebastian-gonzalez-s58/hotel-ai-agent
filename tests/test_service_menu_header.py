import unittest
from unittest.mock import patch

from app.agents.v2_turn_planner import plan_v2_turn
from app.core.config import settings
from tests.test_menu_localization import menu_request


class ServiceMenuHeaderTest(unittest.TestCase):
    def menu(self, hotel, locale="es-MX", size=5, enabled=True):
        request = menu_request(locale)
        request.hotel.name = hotel
        request.guest.displayName = "Ana López"
        request.conversation.recentMessages[0].text = "Hola" if locale.startswith("es") else "Hello"
        request.availableOfferings = request.availableOfferings[:size]
        for offering in request.availableOfferings:
            offering.inputSchema["x-chatbotinn-localization"] = {
                "variants": {locale: {offering.name: offering.name[:20]}}}
        with patch.object(settings, "service_menu_hotel_header", enabled), \
                patch("app.services.localized_content.call_openai_json_result") as translate:
            result = plan_v2_turn(request)
        translate.assert_not_called()
        self.assertEqual([], result.toolCalls)
        message, = result.messages
        self.assertEqual(message.text, message.interaction.body)
        self.assertEqual([f"offering:{o.offeringCode}" for o in request.availableOfferings],
                         [o.id for o in message.interaction.options])
        return message.interaction

    def test_hotel_header_keeps_greeting_and_list(self):
        menu = self.menu("  Hotel  Cristalino\nBacalar  ")
        self.assertEqual("Hotel Cristalino Bacalar", menu.title)
        self.assertEqual("Hola, Ana. ¿En qué podemos ayudarte hoy?", menu.body)
        self.assertEqual("Ver servicios", menu.buttonText)
        self.assertEqual("LIST", menu.type)

    def test_guest_language_does_not_change_hotel_name(self):
        menu = self.menu("Hotel Bahía del Sol", "en", 2)
        self.assertEqual("Hotel Bahía del Sol", menu.title)
        self.assertEqual("Hello, Ana. How can we help you today?", menu.body)
        self.assertEqual("BUTTONS", menu.type)

    def test_fallback_and_isolation(self):
        for invalid in (" ", "ChatbotInn Hotel", "A" * 61, "🌊" * 31):
            self.assertEqual("Servicios del hotel", self.menu(invalid).title)
        self.assertEqual("Hotel services", self.menu("Another Hotel", "en", enabled=False).title)
        self.assertEqual("A" * 60, self.menu("A" * 60).title)
