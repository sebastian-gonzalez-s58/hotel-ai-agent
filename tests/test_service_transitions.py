"""Replay scope decisions without network access or executing the planned tools."""
import json
import unittest

from app.agents.v2_scope_router import ScopeDecision
from app.agents.v2_turn_planner import plan_v2_turn
from app.schemas.v2_turns import DomainToolName
from tests.conversation_regression.library import Event, ModelReply, load_cases, profiles
from tests.conversation_regression.model_runtime import scripted_runtime
from tests.conversation_regression.session import ConversationSession
from tests.test_maintenance_questions import request_for_question


WEB = {"ROOM_SERVICE": "WEB_ORDER", "SPA_SHOP": "WEB_ORDER", "SPA": "WEB_BOOKING"}
FAULT = "hola el aire acondicionado no funciona"
INTENTS = {
    "ROOM_SERVICE": ("Quiero pedir una sopa a mi habitación", "OPEN_GUEST_ORDER_SESSION"),
    "SPA_SHOP": ("Quiero comprar el perfume del spa", "OPEN_GUEST_ORDER_SESSION"),
    "SPA": ("Quiero reservar un masaje mañana", "OPEN_GUEST_BOOKING_SESSION"),
    "FAQ": ("¿Cuál es el horario de la alberca?", "SEARCH_KNOWLEDGE"),
    "MAINTENANCE": (FAULT, "START_SERVICE"),
    "FRONT_DESK": ("Necesito hablar con alguien de recepción", "START_SERVICE"),
}


def request_for(previous, text):
    case = next(c for c in load_cases() if c.id == "SC-009-delivered-buttons-es")
    session = ConversationSession(case, profiles()["hotel"])
    request = session.receive(Event(kind="guest", text=text))
    order = next(o for o in request.availableOfferings if o.offeringCode == "ROOM_SERVICE")
    shop = order.model_copy(deep=True)
    shop.offeringCode, shop.name = "SPA_SHOP", "Tienda del spa"
    request.availableOfferings.append(shop)
    for offering in request.availableOfferings:
        if offering.offeringCode in WEB:
            offering.guestExperience = WEB[offering.offeringCode]
    request.toolPolicy.allowedTools.extend([
        DomainToolName.OPEN_GUEST_ORDER_SESSION,
        DomainToolName.OPEN_GUEST_BOOKING_SESSION,
        DomainToolName.UPDATE_MAINTENANCE_VISIT,
    ])
    if previous:
        state = {"pendingOffering": previous, "capturedFields": {}, "readyToStart": False}
        if previous in WEB:
            state.update(phase=WEB[previous], awaitingExplicitConfirmation=False)
        request.conversation.summary = json.dumps(state)
    return request


def replay(request, target, **overrides):
    text = request.conversation.recentMessages[-1].text
    # Replay the contradictory pair from the incident through the real scope router.
    decision = ScopeDecision(
        kind="CONTEXT_REPLY", offeringCode=target, relevantText=text,
        hasRequestDetails=True, containsUnrelatedTopic=False, confidence=.95,
        visitLocation="ROOM" if text == FAULT else "UNKNOWN",
    )
    payload = decision.model_dump() | overrides
    with scripted_runtime([ModelReply(purpose="V2_HOTEL_SCOPE", payload=payload)]):
        return plan_v2_turn(request)


def planned_call(request, target):
    response = replay(request, target)
    call, = response.toolCalls
    return call


class ServiceTransitionTest(unittest.TestCase):
    def test_fault_after_delivered_order_with_stale_or_cleared_summary(self):
        for previous in ("ROOM_SERVICE", None):
            with self.subTest(previous=previous):
                request = request_for(previous, FAULT)
                self.assertEqual("DELIVERED", request.recentOperations[0].detailedStatus)
                self.assertFalse(request.activeOperations)
                call = planned_call(request, "MAINTENANCE")
                self.assertEqual("START_SERVICE", call.toolName)
                self.assertEqual("MAINTENANCE", call.arguments["offeringCode"])
                self.assertEqual(FAULT, call.arguments["input"]["issue"])
                self.assertEqual("ROOM", call.arguments["input"]["maintenanceVisit"]["location"])
                self.assertIsNone(call.targetOperationId)
                self.assertEqual([request.conversation.recentMessages[-1].messageId], call.evidenceMessageIds)

    def test_explicit_switch_uses_current_service_while_same_service_still_continues(self):
        for previous in (*WEB, "FAQ", "MAINTENANCE"):
            for target, (text, tool) in INTENTS.items():
                with self.subTest(previous=previous, target=target):
                    request = request_for(previous, text)
                    call = planned_call(request, target)
                    self.assertEqual(tool, call.toolName)
                    self.assertEqual(target, call.arguments["offeringCode"])
                    self.assertEqual([request.conversation.recentMessages[-1].messageId], call.evidenceMessageIds)
                    if target == "FAQ":
                        self.assertEqual(text, call.arguments["query"])

    def test_unmatched_confirmation_or_orphan_reply_asks_instead_of_dispatching(self):
        for previous, target in (("ROOM_SERVICE", "SPA"), ("SPA", "MAINTENANCE"),
                                 ("MAINTENANCE", "ROOM_SERVICE"), (None, None)):
            with self.subTest(previous=previous, target=target):
                request = request_for(previous, "Sí, por favor")
                result = replay(request, target, hasRequestDetails=False, replyAction="CONFIRM",
                                replyActionConfidence=.99, replyActionEvidence="Sí, por favor")
                self.assertFalse(result.toolCalls)
                self.assertEqual(["CLARIFICATION"], [message.purpose for message in result.messages])

    def test_answer_to_focused_staff_question_preserves_its_task_despite_web_summary(self):
        text = "Pueden pasar después de las cinco"
        for previous in WEB:
            with self.subTest(previous=previous):
                request = request_for(previous, text)
                question = request_for_question(text)
                request.activeOperations = question.activeOperations
                task = request.activeOperations[0].pendingConversationTasks[0]
                request.conversation.focusedConversationTaskId = task.conversationTaskId
                call = planned_call(request, "MAINTENANCE")
                self.assertEqual("COMPLETE_CONVERSATION_TASK", call.toolName)
                self.assertEqual(task.conversationTaskId, call.targetConversationTaskId)
                self.assertEqual({"maintenanceGuestAnswer": text}, call.arguments["result"])
