"""The configured offering controls the order heading, independently of the guest's locale."""
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.agents.v2_turn_planner import plan_v2_turn
from app.schemas.v2_turns import ToolResult
from tests.conversation_regression.model_runtime import scripted_runtime
from tests.test_guest_order_sessions import request_for
from tests import test_room_service_status


class GuestOrderTitlesTest(unittest.TestCase):
    def checkout(self, locale, name, amendment=False):
        request = request_for("ROOM_SERVICE", locale)
        request.availableOfferings[0].name = name
        request.availableOfferings.insert(0, request_for("SPA_SHOP").availableOfferings[0])
        request.trigger.eventPayload["languageContext"] = {"version": 1, "explicit": True}
        url = "https://hotel.example/guest/order#token=opaque_TEST-23"
        request.previousToolResults = [ToolResult(
            toolCallId=uuid4(), toolName="OPEN_GUEST_ORDER_SESSION", status="SUCCEEDED",
            result={"offeringCode": "ROOM_SERVICE", "url": url, "amendment": amendment},
        )]
        with scripted_runtime([], localize=True):
            response = plan_v2_turn(request)
        self.assertFalse(response.toolCalls)
        self.assertNotIn("LOCALIZATION_REQUIRED", response.warnings)
        self.assertEqual(1, response.messages[0].text.count(url))
        return response.messages[0].text

    def test_open_and_reissued_links_follow_the_current_name_in_both_languages(self):
        for locale, phrase, action in [("es-MX", "Elige tus platillos", "Actualiza tu pedido"),
                                       ("en-US", "Choose your dishes", "Update your order")]:
            for name in ("Restaurante", "  Café\n   del Lago "):
                title = " ".join(name.split())
                with self.subTest(locale=locale, name=name):
                    self.assertTrue(self.checkout(locale, name).startswith(f"*{title}*\n\n{phrase}"))
                    self.assertTrue(self.checkout(locale, name, True).startswith(f"*{title} · {action}*\n\n"))

    def test_offering_name_is_protected_for_translated_guest_copy(self):
        with patch("app.services.localized_content.translate_batch",
                   side_effect=lambda texts, *a, **kw: (texts, None)) as translate:
            self.checkout("fr", "Le Lac")
        self.assertIn("Le Lac", translate.call_args.args[2])

    def test_old_order_buttons_use_the_matching_name_or_a_neutral_heading(self):
        fixture = test_room_service_status.RoomServiceStatusTest()
        request = fixture.request()
        operation = fixture.bind(request)
        offering = next(o for o in request.availableOfferings if o.offeringCode == "ROOM_SERVICE")
        offering.name = "Café del Lago"
        response = fixture.run_turn(request)
        self.assertIn("*Café del Lago*", response.messages[0].text)
        request.availableOfferings.remove(offering)
        response = fixture.run_turn(request)
        self.assertIn(operation.referenceCode, response.messages[0].text)
        self.assertNotIn("Café del Lago", response.messages[0].text)
        self.assertNotIn("Servicio a la habitación", response.messages[0].text)
