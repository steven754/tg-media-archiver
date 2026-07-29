import unittest
from datetime import datetime

from app.services.archive_paths import build_destination, slugify_folder


class ArchivePathTest(unittest.TestCase):
    def test_album_messages_share_one_folder(self):
        first = build_destination("旅行 图片", datetime(2026, 7, 29, 10, 0), 1001, 998877, ".jpg")
        second = build_destination("旅行 图片", datetime(2026, 7, 29, 10, 1), 1002, 998877, ".mp4")
        self.assertEqual(first.relative_folder, second.relative_folder)
        self.assertEqual(first.relative_folder.as_posix(), "旅行-图片/2026-07-29/album_998877")

    def test_single_message_uses_message_folder(self):
        destination = build_destination("channel", datetime(2026, 7, 29), 42, None, "mp4")
        self.assertEqual(destination.relative_path.as_posix(), "channel/2026-07-29/message_42/42_01.mp4")

    def test_slugify_folder(self):
        self.assertEqual(slugify_folder("  News / Daily!  "), "news-daily")


if __name__ == "__main__":
    unittest.main()
