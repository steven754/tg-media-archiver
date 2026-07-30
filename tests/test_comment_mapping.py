from __future__ import annotations

import unittest
from types import SimpleNamespace

from app.services.comment_mapping import discussion_root, reply_root_id


class CommentMappingTests(unittest.TestCase):
    def test_direct_reply_uses_replied_message_as_root(self):
        message = SimpleNamespace(
            reply_to=SimpleNamespace(reply_to_top_id=None, reply_to_msg_id=100)
        )
        self.assertEqual(reply_root_id(message), 100)

    def test_nested_reply_uses_thread_top_message(self):
        message = SimpleNamespace(
            reply_to=SimpleNamespace(reply_to_top_id=100, reply_to_msg_id=125)
        )
        self.assertEqual(reply_root_id(message), 100)

    def test_non_reply_is_not_a_comment(self):
        self.assertIsNone(reply_root_id(SimpleNamespace(reply_to=None)))

    def test_discussion_root_matches_original_channel_post(self):
        wrong = SimpleNamespace(fwd_from=SimpleNamespace(channel_post=40))
        expected = SimpleNamespace(fwd_from=SimpleNamespace(channel_post=42))
        discussion = SimpleNamespace(messages=[wrong, expected])
        self.assertIs(discussion_root(discussion, 42), expected)


if __name__ == "__main__":
    unittest.main()
