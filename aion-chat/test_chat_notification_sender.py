import sys
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ws as ws_module


class WebSocketNotificationSenderTests(unittest.TestCase):
    def test_broadcast_payload_adds_configured_sender_to_private_assistant_message(self):
        event = {
            "type": "msg_created",
            "data": {
                "id": "msg_test",
                "conv_id": "conv_test",
                "role": "assistant",
                "content": "hello",
            },
        }

        with patch("config.load_worldbook", return_value={"ai_name": "Configured Companion"}):
            enriched = ws_module._with_private_notification_sender(event)

        self.assertEqual(enriched["data"]["sender"], "Configured Companion")
        self.assertEqual(enriched["data"]["sender_name"], "Configured Companion")
        self.assertNotIn("sender", event["data"])

    def test_broadcast_payload_keeps_chatroom_sender_id_and_adds_configured_sender_name(self):
        with patch("chatroom.get_chatroom_names", return_value=("主人", "主伴侣名", "二号伴侣名")):
            aion_event = {
                "type": "chatroom_msg_created",
                "data": {
                    "id": "cm_aion",
                    "room_id": "room_test",
                    "sender": "aion",
                    "content": "hello",
                },
            }
            connor_event = {
                "type": "chatroom_msg_created",
                "data": {
                    "id": "cm_connor",
                    "room_id": "room_test",
                    "sender": "connor",
                    "content": "hi",
                },
            }

            enriched_aion = ws_module._with_notification_sender(aion_event)
            enriched_connor = ws_module._with_notification_sender(connor_event)

        self.assertEqual(enriched_aion["data"]["sender"], "aion")
        self.assertEqual(enriched_aion["data"]["sender_name"], "主伴侣名")
        self.assertNotIn("sender_name", aion_event["data"])

        self.assertEqual(enriched_connor["data"]["sender"], "connor")
        self.assertEqual(enriched_connor["data"]["sender_name"], "二号伴侣名")
        self.assertNotIn("sender_name", connor_event["data"])

    def test_broadcast_payload_leaves_chatroom_user_and_system_without_ai_sender_name(self):
        for sender in ("user", "system"):
            event = {
                "type": "chatroom_msg_created",
                "data": {
                    "id": f"cm_{sender}",
                    "room_id": "room_test",
                    "sender": sender,
                    "content": "hello",
                },
            }
            enriched = ws_module._with_notification_sender(event)
            self.assertEqual(enriched["data"]["sender"], sender)
            self.assertNotIn("sender_name", enriched["data"])

    def test_broadcast_payload_preserves_explicit_chatroom_sender_name(self):
        event = {
            "type": "chatroom_msg_created",
            "data": {
                "id": "cm_custom",
                "room_id": "room_test",
                "sender": "connor",
                "sender_name": "自定义显示名",
                "content": "hello",
            },
        }
        with patch("chatroom.get_chatroom_names", return_value=("主人", "主伴侣名", "二号伴侣名")):
            enriched = ws_module._with_notification_sender(event)
        self.assertEqual(enriched["data"]["sender"], "connor")
        self.assertEqual(enriched["data"]["sender_name"], "自定义显示名")


if __name__ == "__main__":
    unittest.main()
