import unittest
from unittest.mock import patch
from uuid import uuid4

from app.agents.maintenance_visit import TOOL, PREFIX
from app.agents.v2_turn_planner import plan_v2_turn
from app.schemas.v2_turns import ToolResult
from app.services.telemetry_client import OpenAiTokenUsage
from tests import test_maintenance_new_request as reports


class MaintenanceVisitTest(unittest.TestCase):
    def setUp(self):
        self.req = reports.new_request("Hay una fuga en mi baño", pending=False)
        self.req.toolPolicy.allowedTools.append(TOOL)
        self.msg = self.req.conversation.recentMessages[-1]
        self.scope = reports.MaintenanceNewRequestTest().scope(self.req)
        self.op = self.req.recentOperations[0].model_copy(deep=True)
        self.op.operationId = uuid4()
        self.op.detailedStatus = "MAINTENANCE_IN_PROGRESS"
        self.op.lifecycle = "WAITING_FOR_STAFF"
        self.op.pendingConversationTasks = []
        self.visit = dict(location="ROOM", timing="UNKNOWN", priority="URGENT", absence="UNKNOWN",
                          next="NOW", token=str(uuid4()))
        self.op.input = {"maintenanceVisit": self.visit}

    def run_turn(self):
        with patch("app.agents.v2_turn_planner.classify_hotel_scope", return_value=(self.scope, OpenAiTokenUsage())):
            return plan_v2_turn(self.req)

    def test_start(self):
        self.scope.visitLocation = "ROOM"
        self.scope.visitPriority = "URGENT"
        call, = self.run_turn().toolCalls
        self.assertEqual(call.arguments["input"]["maintenanceVisit"]["priority"], "URGENT")
        self.assertEqual(call.arguments["input"]["issue"], self.msg.text)

    def test_receipts(self):
        for step, question in [("NOW", "ahora"), ("WHEN", "Qué día"), ("ABSENCE", "si no estás"),
                               ("LOCATION", "Dónde"), ("AREA", "parte del hotel")]:
            self.visit["next"] = step
            self.req.previousToolResults = [ToolResult(toolCallId=uuid4(), toolName="START_SERVICE", status="SUCCEEDED",
                result=dict(offeringCode="MAINTENANCE", operationId=str(self.op.operationId),
                            referenceCode="REQ-TEST", maintenanceVisit=self.visit))]
            msg, = self.run_turn().messages
            self.assertIn(question, msg.text)
            if step != "AREA":
                self.assertTrue(msg.interaction.options[0].id.startswith(PREFIX))

    def test_button_and_stale(self):
        self.req.activeOperations = [self.op]
        self.msg.interactionReplyId = f"{PREFIX}{self.op.operationId}:{self.visit['token']}:NOW"
        call, = self.run_turn().toolCalls
        self.assertEqual(call.arguments["patch"], {"choice": "NOW"})
        self.assertEqual(call.targetOperationId, self.op.operationId)
        self.visit["token"] = str(uuid4())
        self.assertFalse(self.run_turn().toolCalls)

    def test_time_reply(self):
        self.req.activeOperations = [self.op]
        self.scope.kind = "CONTEXT_REPLY"
        self.msg.text = self.scope.visitEvidence = self.scope.relevantText = "Mañana cuando salgamos a desayunar"
        self.scope.visitReply = True
        self.scope.visitTiming = "MORNING"
        self.scope.visitDate = "2026-12-16"
        call, = self.run_turn().toolCalls
        self.assertEqual(call.toolName, TOOL)
        self.assertEqual(call.arguments["patch"]["timing"], "MORNING")
        self.assertEqual(call.arguments["patch"]["absence"], "UNKNOWN")

    def test_unlinked_yes_cannot_authorize_absence(self):
        self.req.activeOperations = [self.op]
        self.visit["next"] = "ABSENCE"
        self.scope.kind = "CONTEXT_REPLY"
        self.msg.text = self.scope.visitEvidence = self.scope.relevantText = "sí"
        self.scope.visitReply = True
        self.scope.visitAbsence = "ALLOWED"
        call, = self.run_turn().toolCalls
        self.assertNotEqual(call.arguments["patch"].get("absence"), "ALLOWED")
