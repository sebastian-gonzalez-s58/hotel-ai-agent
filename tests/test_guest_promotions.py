"""Exercise hotel-scope classification through the planner without sending a real turn."""
import json
import unittest
from unittest.mock import patch

import httpx

from app.agents.v2_turn_planner import plan_v2_turn
from app.core.config import settings
from app.services.chatbotinn_client import get_guest_promotions
from app.services.openai_client import OpenAiJsonResult
from app.services.telemetry_client import OpenAiTokenUsage
from tests.test_guest_booking_sessions import request_for as booking_request
from tests.test_guest_order_sessions import request_for as order_request
from tests.test_v2_scope_router import decision, request_for


def promotion(**changes):
    return dict({"name": "Happy Hour", "type": "PERCENT", "value": 20, "currency": "MXN",
                 "scope": "CATEGORY", "offeringCodes": ["ROOM_SERVICE"], "includeExtras": False,
                 "targets": ["Bebidas"], "exclusions": ["Vinos"], "activeNow": True,
                 "windows": [{"startTime": "16:00", "endTime": "19:00"}]}, **changes)


def appointment():
    return promotion(name="Spa", scope="ITEM", offeringCodes=["SPA"], targets=["Facial"],
                     type="SPECIAL_PRICE", value=840, exclusions=[], activeNow=False,
                     windows=[{"startTime": "20:00", "endTime": "24:00"}])


class PromotionTest(unittest.TestCase):
    def setUp(self):
        self.request = order_request()
        self.request.availableOfferings[0].name = "Room service"
        self.request.availableOfferings += booking_request().availableOfferings
        self.request.toolPolicy.allowedTools.append("OPEN_GUEST_BOOKING_SESSION")
        self.request.conversation.recentMessages[-1].interactionReplyId = None
        self.request.trigger.eventPayload["languageContext"] = {"version": 1}
        self.scope = self.enterContext(patch("app.agents.v2_scope_router.call_openai_json_result"))
        self.lookup = self.enterContext(patch("app.agents.guest_promotions.get_guest_promotions"))
        self.lookup.return_value = {"promotions": [promotion(), appointment()]}
        for target in ("app.agents.v2_turn_planner.call_openai_json_result", "app.services.localized_content.call_openai_json_result"):
            self.enterContext(patch(target, side_effect=AssertionError("Unexpected generation")))

    def ask(self, text="¿Qué promociones tienen hoy?", when="TODAY", service=None, language="es-MX"):
        self.request.conversation.recentMessages[-1].text = text
        response = decision("HOTEL_QUESTION", text, service, details=False)
        response.promotionQuery = when
        response.detectedLanguage = language
        response.languageConfidence = .98
        self.scope.return_value = OpenAiJsonResult(response.model_dump(), OpenAiTokenUsage(total_tokens=17), None)
        result = plan_v2_turn(self.request)
        self.assertEqual(result.usage.totalTokens, 17)
        self.assertEqual(result.disposition, "RESPONSE_READY")
        self.assertFalse(result.toolCalls)
        self.assertEqual(len(result.messages), 1)
        self.assertEqual(result.updatedConversationSummary, self.request.conversation.summary)
        return result.messages[0]

    def test_today_lists_offers_with_hours_exclusions_and_real_service_buttons(self):
        self.request.conversation.summary = json.dumps({"pendingOffering": "SPA", "phase": "WEB_BOOKING"})
        msg = self.ask()
        for field in ("20% de descuento", "16:00–19:00", "Excepto Vinos", "Bebidas", "840 MXN",
                      "20:00–24:00", "Inicio de la cita", "Extras por separado"):
            self.assertIn(field, msg.text)
        self.assertEqual(msg.text, msg.interaction.body)
        self.assertEqual({"offering:ROOM_SERVICE", "offering:SPA"}, {o.id for o in msg.interaction.options})
        self.assertIn("promotionQuery", self.scope.call_args.kwargs["response_schema"]["required"])
        self.lookup.assert_called_once_with()
        self.request.conversation.recentMessages[-1].interactionReplyId = "offering:SPA"
        next_turn = plan_v2_turn(self.request)
        self.assertEqual(["OPEN_GUEST_BOOKING_SESSION"], [c.toolName for c in next_turn.toolCalls])
        self.lookup.assert_called_once_with()

    def test_now_does_not_include_upcoming_or_non_guest_services(self):
        self.lookup.return_value["promotions"].append(promotion(name="Internal", offeringCodes=["HIDDEN"]))
        msg = self.ask("Any deals right now?", "NOW", language="en-US")
        self.assertEqual(msg.language, "en-US")
        self.assertIn("20% off", msg.text)
        self.assertNotIn("Facial", msg.text)
        self.assertNotIn("Internal", msg.text)
        self.assertEqual(["offering:ROOM_SERVICE"], [o.id for o in msg.interaction.options])

    def test_scope_does_not_show_irrelevant_promotions(self):
        msg = self.ask("¿Y el spa?", service="SPA")
        self.assertIn("Facial", msg.text)
        self.assertNotIn("Happy Hour", msg.text)
        msg = self.ask("¿Y el spa ahorita?", when="NOW", service="SPA")
        self.assertIn("no hay promociones activas", msg.text)
        self.assertIsNone(msg.interaction)

    def test_amount_offer_and_long_response(self):
        self.lookup.return_value["promotions"] = [
            promotion(type="AMOUNT", value=52.5, name="Día " + str(i), windows=[], includeExtras=True,
                      targets=["X" * 80, "Y" * 80, "Z" * 80]) for i in range(15)]
        msg = self.ask()
        self.assertIn("52.5 MXN de descuento", msg.text)
        self.assertIn("Todo el día", msg.text)
        self.assertNotIn("Extras por separado", msg.text)
        self.assertNotIn("Día 14", msg.text)
        self.assertIsNone(msg.interaction)
        self.assertLessEqual(len(msg.text), 4096)

    def test_future_date_does_not_invent_a_price(self):
        msg = self.ask("¿Y para mañana?", when="OTHER_DATE", service="SPA")
        self.assertIn("otra fecha", msg.text)
        self.assertNotIn("840", msg.text)
        self.lookup.assert_not_called()

    def test_empty_and_outage_are_distinct_without_folios(self):
        self.lookup.return_value = {"promotions": []}
        self.assertIn("No hay promociones", self.ask().text)
        for invalid in (None, {"promotions": [promotion(value="invalid")]},
                        {"promotions": [promotion(scope="ITEM", targets=[])]}):
            self.lookup.return_value = invalid
            self.assertIn("No pude consultar", self.ask().text)

    def test_ordinary_faq_does_not_query_pricing(self):
        question = "¿A qué hora abren la alberca?"
        request = request_for(question)
        self.scope.return_value = OpenAiJsonResult(
            decision("HOTEL_QUESTION", question, "FAQ").model_dump(), OpenAiTokenUsage(), None)
        result = plan_v2_turn(request)
        self.assertEqual(["SEARCH_KNOWLEDGE"], [c.toolName for c in result.toolCalls])
        self.lookup.assert_not_called()

    def test_live_lookup_bypasses_catalog_cache_and_does_not_forward_guest_data(self):
        with patch.object(settings, "chatbotinn_api_base_url", "https://hotel.example"), \
             patch.object(settings, "chatbotinn_api_internal_token", "offline-test"), \
             patch("app.services.chatbotinn_client._request") as get:
            get.side_effect = [{"promotions": [promotion()]}, {"promotions": []}, httpx.ReadTimeout("offline")]
            self.assertEqual(1, len(get_guest_promotions()["promotions"]))
            self.assertEqual([], get_guest_promotions()["promotions"])
            self.assertIsNone(get_guest_promotions())
            self.assertEqual(3, get.call_count)
            for call in get.call_args_list:
                self.assertEqual(("GET", "/api/agent/promotions"), call.args)
                self.assertEqual({"timeout"}, set(call.kwargs))
