import unittest
from types import SimpleNamespace

from app.agents.room_service_status import resolve_order
from app.agents.maintenance_questions import select_question
from app.services.notification_localization import reviewed_notification


class GuestFoliosTest(unittest.TestCase):
    def setUp(self):
        self.op = SimpleNamespace(operationId='one', offeringCode='ROOM_SERVICE',
                                  referenceCode='123456', legacyReferenceCode='REQ-20261111-123456AB')
        self.request = SimpleNamespace(activeOperations=[self.op], recentOperations=[],
                                       trigger=SimpleNamespace(operationId=None, conversationTaskId=None))
        self.message = SimpleNamespace(text='', operationIds=[], conversationTaskIds=[])

    def test_old_and_new_select_same_order(self):
        for text in ('Folio: 123456', 'req-20261111-123456ab'):
            self.message.text = text
            self.assertIs(self.op, resolve_order(self.request, self.message, button=False))

    def test_wrong_or_ambiguous_number_never_falls_back_to_only_order_or_question(self):
        task = SimpleNamespace(operationId='one', taskType='MAINTENANCE_GUEST_QUESTION')
        self.op.pendingConversationTasks = [task]
        for number in ('1234567', '654321', 'REQ-20261111-123456AC', '123456 y 765432'):
            self.message.text = 'Folio: ' + number
            self.op.offeringCode = 'ROOM_SERVICE'
            self.assertIsNone(resolve_order(self.request, self.message, button=False))
            self.op.offeringCode = 'MAINTENANCE'
            self.assertIsNone(select_question(self.request, self.message))
        self.message.text = '123456: sí'
        self.assertIs(task, select_question(self.request, self.message))

    def test_reviewed_translation_keeps_public_number(self):
        msg = 'Folio: 100001\n\n*Pedido entregado*\n\nEsperamos que disfrutes tu comida. ¡Buen provecho!'
        self.assertTrue(reviewed_notification(msg, 'en-US').startswith('Reference: 100001\n\n*'))
