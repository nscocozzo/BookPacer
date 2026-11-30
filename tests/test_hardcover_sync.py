"""Tests for mapping Hardcover library rows into BookPacer."""

import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bookpacer import due, hardcover_sync, remind


def _row(
    *,
    user_book_id=99,
    book_id=500,
    status_id=2,
    title="The Familiar",
    author="Leigh Bardugo",
    progress_pages=184,
    read_pages=294,
    edition_pages=294,
    book_pages=273,
    finished_at=None,
    read_id=7,
    extra_reads=None,
):
    reads = [
        {
            "id": read_id,
            "progress_pages": progress_pages,
            "finished_at": finished_at,
            "edition_id": 7,
            "edition": {"id": 7, "pages": read_pages},
        }
    ]
    if extra_reads:
        reads.extend(extra_reads)
    return {
        "id": user_book_id,
        "book_id": book_id,
        "status_id": status_id,
        "edition_id": 8,
        "edition": {"id": 8, "pages": edition_pages},
        "book": {
            "id": book_id,
            "title": title,
            "pages": book_pages,
            "contributions": [
                {
                    "contribution": "Illustrator",
                    "author": {"name": "Someone Else"},
                },
                {"contribution": "Author", "author": {"name": author}},
            ],
        },
        "user_book_reads": reads,
    }


def _payload(rows):
    return {"data": {"me": [{"id": 1, "user_books": rows}]}}


class FakeResponse:
    def __init__(self, payload, status=200):
        self.status = status
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class MapUserBookTests(unittest.TestCase):
    def test_currently_reading_prefers_the_edition_being_read(self):
        mapped = hardcover_sync.map_user_book(_row())
        self.assertEqual(mapped["status"], "reading")
        self.assertEqual(mapped["hardcover_user_book_id"], 99)
        self.assertEqual(mapped["hardcover_book_id"], 500)
        self.assertEqual(mapped["hardcover_edition_id"], 7)
        self.assertEqual(mapped["current_page"], 184)
        # Read edition is 294. The catalog book is 273 and the library
        # edition is also 294; the read's edition wins.
        self.assertEqual(mapped["total_pages"], 294)
        self.assertEqual(mapped["author"], "Leigh Bardugo")
        self.assertEqual(mapped["title"], "The Familiar")

    def test_falls_back_to_library_edition_then_book_pages(self):
        row = _row(read_pages=None, edition_pages=300, book_pages=273)
        self.assertEqual(hardcover_sync.map_user_book(row)["total_pages"], 300)
        self.assertEqual(
            hardcover_sync.map_user_book(row)["hardcover_edition_id"], 7
        )

        row = _row(read_pages=None, edition_pages=None, book_pages=273)
        row["user_book_reads"][0]["edition"] = None
        row["user_book_reads"][0]["edition_id"] = None
        row["edition"] = None
        row["edition_id"] = None
        mapped = hardcover_sync.map_user_book(row)
        self.assertEqual(mapped["total_pages"], 273)
        self.assertIsNone(mapped["hardcover_edition_id"])

    def test_uses_unfinished_read_not_an_older_finished_one(self):
        row = _row(
            progress_pages=184,
            read_id=3,
            extra_reads=[
                {
                    "id": 9,
                    "progress_pages": 294,
                    "finished_at": "2024-01-01",
                    "edition": {"id": 1, "pages": 400},
                }
            ],
        )
        mapped = hardcover_sync.map_user_book(row)
        self.assertEqual(mapped["current_page"], 184)
        self.assertEqual(mapped["total_pages"], 294)

    def test_paused_status(self):
        mapped = hardcover_sync.map_user_book(_row(status_id=4, progress_pages=40))
        self.assertEqual(mapped["status"], "paused")
        self.assertEqual(mapped["current_page"], 40)

    def test_ignores_other_statuses(self):
        self.assertIsNone(hardcover_sync.map_user_book(_row(status_id=3)))

    def test_missing_title_aborts(self):
        row = _row()
        row["book"]["title"] = "  "
        with self.assertRaises(hardcover_sync.HardcoverSyncError):
            hardcover_sync.map_user_book(row)

    def test_missing_progress_is_none_not_zero(self):
        row = _row(progress_pages=None)
        self.assertIsNone(hardcover_sync.map_user_book(row)["current_page"])


class ApplySyncTests(unittest.TestCase):
    def test_stale_hand_entered_book_keeps_its_due_date(self):
        data = {
            "books": [
                {
                    "title": "The Familiar",
                    "author": "Leigh Bardugo",
                    "total_pages": 273,
                    "current_page": 51,
                    "due_date": "2026-11-01",
                }
            ],
            "to_be_continued": [],
            "settings": {"webhook_url": "https://discord.example/hook"},
        }
        summary = hardcover_sync.apply_hardcover_entries(
            data, [hardcover_sync.map_user_book(_row())]
        )
        self.assertEqual(len(data["books"]), 1)
        book = data["books"][0]
        self.assertEqual(book["current_page"], 184)
        self.assertEqual(book["total_pages"], 294)
        self.assertEqual(book["due_date"], "2026-11-01")
        self.assertEqual(book["hardcover_user_book_id"], 99)
        self.assertEqual(book["hardcover_book_id"], 500)
        self.assertEqual(data["settings"]["webhook_url"], "https://discord.example/hook")
        self.assertIn("1 currently reading", summary)
        self.assertEqual(data["due_dates"]["user_book:99"], "2026-11-01")

    def test_title_change_updates_the_same_hardcover_book(self):
        data = {
            "books": [
                {
                    "title": "Working Title",
                    "author": "Leigh Bardugo",
                    "total_pages": 273,
                    "current_page": 51,
                    "due_date": "2026-12-01",
                    "hardcover_user_book_id": 99,
                    "hardcover_book_id": 500,
                }
            ],
            "to_be_continued": [],
            "settings": {},
        }
        hardcover_sync.apply_hardcover_entries(
            data, [hardcover_sync.map_user_book(_row(title="The Familiar"))]
        )
        self.assertEqual(len(data["books"]), 1)
        self.assertEqual(data["books"][0]["title"], "The Familiar")
        self.assertEqual(data["books"][0]["due_date"], "2026-12-01")

    def test_two_books_with_the_same_title_stay_separate(self):
        data = {"books": [], "to_be_continued": [], "settings": {}}
        entries = [
            hardcover_sync.map_user_book(
                _row(user_book_id=1, book_id=10, title="Dune", author="Frank Herbert")
            ),
            hardcover_sync.map_user_book(
                _row(user_book_id=2, book_id=11, title="Dune", author="Frank Herbert")
            ),
        ]
        hardcover_sync.apply_hardcover_entries(data, entries)
        self.assertEqual(len(data["books"]), 2)
        self.assertEqual(
            {book["hardcover_user_book_id"] for book in data["books"]}, {1, 2}
        )

    def test_ambiguous_unlinked_titles_are_not_merged(self):
        data = {
            "books": [
                {
                    "title": "Dune",
                    "author": "Frank Herbert",
                    "total_pages": 100,
                    "current_page": 1,
                    "due_date": "2026-10-01",
                },
                {
                    "title": "Dune",
                    "author": "Frank Herbert",
                    "total_pages": 200,
                    "current_page": 2,
                    "due_date": "2026-10-02",
                },
            ],
            "to_be_continued": [],
            "settings": {},
        }
        hardcover_sync.apply_hardcover_entries(
            data,
            [
                hardcover_sync.map_user_book(
                    _row(user_book_id=5, book_id=10, title="Dune", author="Frank Herbert")
                )
            ],
        )
        linked = [book for book in data["books"] if book.get("hardcover_user_book_id")]
        unlinked = [book for book in data["books"] if not book.get("hardcover_user_book_id")]
        self.assertEqual(len(linked), 1)
        self.assertEqual(len(unlinked), 2)
        self.assertIsNone(linked[0]["due_date"])

    def test_book_without_due_date_still_syncs(self):
        data = {"books": [], "to_be_continued": [], "settings": {}}
        hardcover_sync.apply_hardcover_entries(
            data, [hardcover_sync.map_user_book(_row())]
        )
        self.assertEqual(len(data["books"]), 1)
        self.assertIsNone(data["books"][0]["due_date"])
        self.assertEqual(data["books"][0]["current_page"], 184)

    def test_paused_book_moves_to_to_be_continued_and_keeps_due_date(self):
        data = {
            "books": [
                {
                    "title": "The Familiar",
                    "author": "Leigh Bardugo",
                    "total_pages": 273,
                    "current_page": 51,
                    "due_date": "2026-11-15",
                    "hardcover_user_book_id": 99,
                }
            ],
            "to_be_continued": [],
            "settings": {},
        }
        hardcover_sync.apply_hardcover_entries(
            data, [hardcover_sync.map_user_book(_row(status_id=4, progress_pages=60))]
        )
        self.assertEqual(data["books"], [])
        self.assertEqual(len(data["to_be_continued"]), 1)
        paused = data["to_be_continued"][0]
        self.assertEqual(paused["pages_read"], 60)
        self.assertEqual(paused["total_pages"], 294)
        self.assertEqual(paused["book"]["due_date"], "2026-11-15")
        self.assertEqual(paused["hardcover_user_book_id"], 99)

    def test_resume_from_paused_when_hardcover_says_reading(self):
        data = {
            "books": [],
            "to_be_continued": [
                {
                    "title": "The Familiar",
                    "author": "Leigh Bardugo",
                    "pages_read": 60,
                    "total_pages": 294,
                    "hardcover_user_book_id": 99,
                    "book": {
                        "title": "The Familiar",
                        "author": "Leigh Bardugo",
                        "current_page": 60,
                        "total_pages": 294,
                        "due_date": "2026-11-15",
                        "hardcover_user_book_id": 99,
                    },
                }
            ],
            "settings": {},
        }
        hardcover_sync.apply_hardcover_entries(
            data, [hardcover_sync.map_user_book(_row())]
        )
        self.assertEqual(data["to_be_continued"], [])
        self.assertEqual(data["books"][0]["current_page"], 184)
        self.assertEqual(data["books"][0]["due_date"], "2026-11-15")

    def test_manual_books_survive_and_finished_synced_books_do_not(self):
        data = {
            "books": [
                {
                    "title": "Notebook",
                    "author": "",
                    "total_pages": 80,
                    "current_page": 10,
                    "due_date": "2026-12-01",
                },
                {
                    "title": "Done",
                    "author": "A",
                    "total_pages": 100,
                    "current_page": 100,
                    "due_date": "2026-10-01",
                    "hardcover_user_book_id": 4,
                    "hardcover_book_id": 40,
                },
            ],
            "to_be_continued": [],
            "settings": {},
        }
        hardcover_sync.apply_hardcover_entries(data, [])
        self.assertEqual([book["title"] for book in data["books"]], ["Notebook"])
        self.assertEqual(data["due_dates"]["user_book:4"], "2026-10-01")
        self.assertEqual(data["due_dates"]["book:40"], "2026-10-01")

    def test_stored_due_date_applies_to_a_new_book(self):
        data = {
            "books": [],
            "to_be_continued": [],
            "settings": {},
            "due_dates": {"user_book:99": "2026-12-20"},
        }
        hardcover_sync.apply_hardcover_entries(
            data, [hardcover_sync.map_user_book(_row())]
        )
        self.assertEqual(data["books"][0]["due_date"], "2026-12-20")

    def test_missing_progress_does_not_reset_a_known_page(self):
        data = {
            "books": [
                {
                    "title": "The Familiar",
                    "author": "Leigh Bardugo",
                    "total_pages": 294,
                    "current_page": 184,
                    "due_date": "2026-12-01",
                    "hardcover_user_book_id": 99,
                }
            ],
            "to_be_continued": [],
            "settings": {},
        }
        hardcover_sync.apply_hardcover_entries(
            data, [hardcover_sync.map_user_book(_row(progress_pages=None))]
        )
        self.assertEqual(data["books"][0]["current_page"], 184)

    def test_does_not_link_a_book_already_tied_to_another_id(self):
        data = {
            "books": [
                {
                    "title": "The Familiar",
                    "author": "Leigh Bardugo",
                    "total_pages": 294,
                    "current_page": 10,
                    "due_date": "2026-12-01",
                    "hardcover_user_book_id": 1,
                    "hardcover_book_id": 10,
                }
            ],
            "to_be_continued": [],
            "settings": {},
        }
        hardcover_sync.apply_hardcover_entries(
            data,
            [
                hardcover_sync.map_user_book(_row()),
                hardcover_sync.map_user_book(
                    _row(user_book_id=1, book_id=10, progress_pages=11)
                ),
            ],
        )
        by_id = {book["hardcover_user_book_id"]: book for book in data["books"]}
        self.assertEqual(set(by_id), {1, 99})
        self.assertEqual(by_id[1]["due_date"], "2026-12-01")
        self.assertEqual(by_id[1]["current_page"], 11)
        self.assertIsNone(by_id[99]["due_date"])


class FetchTests(unittest.TestCase):
    def _data(self):
        return {
            "books": [
                {
                    "title": "The Familiar",
                    "author": "Leigh Bardugo",
                    "total_pages": 273,
                    "current_page": 51,
                    "due_date": "2026-11-01",
                }
            ],
            "to_be_continued": [],
            "settings": {},
        }

    def test_bearer_token_and_list_shaped_me(self):
        seen = {}

        def urlopen(request, timeout=30):
            seen["url"] = request.full_url
            seen["auth"] = request.get_header("Authorization")
            seen["agent"] = request.get_header("User-agent")
            body = json.loads(request.data.decode("utf-8"))
            seen["query"] = body["query"]
            self.assertEqual(timeout, 30)
            return FakeResponse(_payload([_row()]))

        data = self._data()
        summary = hardcover_sync.sync_hardcover_into(
            data, token="secret-token", urlopen=urlopen
        )
        self.assertEqual(seen["url"], hardcover_sync.HARDCOVER_URL)
        self.assertEqual(seen["auth"], "Bearer secret-token")
        self.assertIn("BookPacer", seen["agent"])
        self.assertIn("progress_pages", seen["query"])
        self.assertIn("status_id: { _in: [2, 4] }", seen["query"])
        self.assertIn("1 currently reading", summary)
        self.assertEqual(data["books"][0]["current_page"], 184)
        self.assertEqual(data["books"][0]["due_date"], "2026-11-01")

    def test_object_shaped_me_is_accepted(self):
        def urlopen(request, timeout=30):
            return FakeResponse({"data": {"me": {"id": 1, "user_books": [_row()]}}})

        data = self._data()
        hardcover_sync.sync_hardcover_into(data, token="t", urlopen=urlopen)
        self.assertEqual(data["books"][0]["current_page"], 184)

    def test_pages_until_a_short_page(self):
        calls = {"n": 0}

        def urlopen(request, timeout=30):
            body = json.loads(request.data.decode("utf-8"))
            offset = body["variables"]["offset"]
            calls["n"] += 1
            if offset == 0:
                return FakeResponse(_payload([_row(user_book_id=1, book_id=1)]))
            if offset == 1:
                return FakeResponse(
                    _payload(
                        [_row(user_book_id=2, book_id=2, title="Second", status_id=4)]
                    )
                )
            return FakeResponse(_payload([]))

        data = {"books": [], "to_be_continued": [], "settings": {}}
        hardcover_sync.sync_hardcover_into(
            data, token="t", urlopen=urlopen, page_size=1
        )
        self.assertEqual(calls["n"], 3)
        self.assertEqual(len(data["books"]), 1)
        self.assertEqual(len(data["to_be_continued"]), 1)

    def test_graphql_error_does_not_change_data(self):
        original = self._data()
        data = json.loads(json.dumps(original))

        def urlopen(request, timeout=30):
            return FakeResponse(
                {"errors": [{"message": "insufficient_scope"}], "data": None}
            )

        with self.assertRaises(hardcover_sync.HardcoverSyncError):
            hardcover_sync.sync_hardcover_into(data, token="t", urlopen=urlopen)
        self.assertEqual(data, original)

    def test_unreachable_does_not_change_data(self):
        original = self._data()
        data = json.loads(json.dumps(original))

        def urlopen(request, timeout=30):
            raise urllib.error.URLError("timed out")

        with self.assertRaises(hardcover_sync.HardcoverSyncError) as caught:
            hardcover_sync.sync_hardcover_into(data, token="t", urlopen=urlopen)
        self.assertIn("unreachable", str(caught.exception))
        self.assertEqual(data, original)

    def test_http_error_does_not_include_a_body(self):
        def urlopen(request, timeout=30):
            raise urllib.error.HTTPError(
                hardcover_sync.HARDCOVER_URL, 401, "Unauthorized", {}, None
            )

        data = self._data()
        before = json.loads(json.dumps(data))
        with self.assertRaises(hardcover_sync.HardcoverSyncError) as caught:
            hardcover_sync.sync_hardcover_into(data, token="t", urlopen=urlopen)
        self.assertIn("HTTP 401", str(caught.exception))
        self.assertNotIn("secret", str(caught.exception))
        self.assertEqual(data, before)

    def test_missing_token_skips_without_changes(self):
        data = self._data()
        before = json.loads(json.dumps(data))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HARDCOVER_API_TOKEN", None)
            summary = hardcover_sync.sync_hardcover_into(data)
        self.assertIsNone(summary)
        self.assertEqual(data, before)


class CliTests(unittest.TestCase):
    def test_cli_writes_only_after_a_successful_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bookpacer.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "books": [
                            {
                                "title": "The Familiar",
                                "author": "Leigh Bardugo",
                                "total_pages": 273,
                                "current_page": 51,
                                "due_date": "2026-11-01",
                            }
                        ],
                        "to_be_continued": [],
                        "settings": {},
                    },
                    fh,
                )
            original = open(path, encoding="utf-8").read()

            with mock.patch.dict(os.environ, {"HARDCOVER_API_TOKEN": "t"}):
                with mock.patch(
                    "bookpacer.hardcover_sync.urllib.request.urlopen",
                    side_effect=urllib.error.URLError("down"),
                ):
                    rc = hardcover_sync.main(["--data-path", path])
            self.assertEqual(rc, 1)
            self.assertEqual(open(path, encoding="utf-8").read(), original)

            def urlopen(request, timeout=30):
                return FakeResponse(_payload([_row()]))

            with mock.patch.dict(os.environ, {"HARDCOVER_API_TOKEN": "t"}):
                with mock.patch(
                    "bookpacer.hardcover_sync.urllib.request.urlopen", urlopen
                ):
                    rc = hardcover_sync.main(["--data-path", path])
            self.assertEqual(rc, 0)
            with open(path, encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertEqual(saved["books"][0]["current_page"], 184)
            self.assertEqual(saved["books"][0]["due_date"], "2026-11-01")

    def test_cli_missing_token_does_not_create_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "missing.json")
            env = os.environ.copy()
            env.pop("HARDCOVER_API_TOKEN", None)
            with mock.patch.dict(os.environ, env, clear=True):
                rc = hardcover_sync.main(["--data-path", path])
            self.assertEqual(rc, 1)
            self.assertFalse(os.path.exists(path))


class DueDateTests(unittest.TestCase):
    def test_cli_sets_due_date_on_a_hardcover_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bookpacer.json")
            rc = due.main(
                ["--user-book-id", "99", "--due-date", "2026-12-15", "--data-path", path]
            )
            self.assertEqual(rc, 0)
            with open(path, encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertEqual(saved["due_dates"]["user_book:99"], "2026-12-15")

            hardcover_sync.apply_hardcover_entries(
                saved, [hardcover_sync.map_user_book(_row())]
            )
            self.assertEqual(saved["books"][0]["due_date"], "2026-12-15")
            self.assertEqual(saved["books"][0]["current_page"], 184)

    def test_cli_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bookpacer.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "books": [
                            {
                                "title": "The Familiar",
                                "author": "Leigh Bardugo",
                                "total_pages": 294,
                                "current_page": 184,
                                "due_date": "2026-12-15",
                                "hardcover_user_book_id": 99,
                            }
                        ],
                        "to_be_continued": [],
                        "settings": {},
                        "due_dates": {"user_book:99": "2026-12-15"},
                    },
                    fh,
                )
            rc = due.main(["--user-book-id", "99", "--clear", "--data-path", path])
            self.assertEqual(rc, 0)
            with open(path, encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertIsNone(saved["books"][0]["due_date"])
            self.assertNotIn("user_book:99", saved.get("due_dates", {}))


class RemindTests(unittest.TestCase):
    def test_remind_sends_saved_data_when_sync_fails(self):
        book = {
            "title": "The Familiar",
            "author": "Leigh Bardugo",
            "total_pages": 294,
            "current_page": 184,
            "due_date": None,
        }
        data = {"books": [book], "to_be_continued": [], "settings": {}}
        with mock.patch.dict(
            os.environ, {"DISCORD_WEBHOOK_URL": "https://discord.example/hook"}
        ):
            with mock.patch("bookpacer.remind.load_data", return_value=data):
                with mock.patch(
                    "bookpacer.remind.sync_hardcover_into",
                    side_effect=hardcover_sync.HardcoverSyncError("down"),
                ):
                    with mock.patch("bookpacer.remind.save_data") as save:
                        with mock.patch(
                            "bookpacer.remind.send_discord_reminder", return_value=True
                        ) as send:
                            rc = remind.main([])
        self.assertEqual(rc, 0)
        send.assert_called_once()
        save.assert_not_called()
        self.assertIsNone(send.call_args[0][1][0]["due_date"])

    def test_remind_no_sync_skips_hardcover(self):
        data = {
            "books": [],
            "to_be_continued": [],
            "settings": {"webhook_url": "https://discord.example/hook"},
        }
        with mock.patch.dict(os.environ, {"DISCORD_WEBHOOK_URL": ""}, clear=False):
            os.environ.pop("DISCORD_WEBHOOK_URL", None)
            with mock.patch("bookpacer.remind.load_data", return_value=data):
                with mock.patch("bookpacer.remind.sync_hardcover_into") as sync:
                    with mock.patch(
                        "bookpacer.remind.send_discord_reminder", return_value=True
                    ):
                        rc = remind.main(["--no-sync"])
        self.assertEqual(rc, 0)
        sync.assert_not_called()


class SystemdUnitTests(unittest.TestCase):
    def test_units_match_the_pi_layout(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        timer = open(
            os.path.join(root, "deploy", "bookpacer-remind.timer"), encoding="utf-8"
        ).read()
        remind_unit = open(
            os.path.join(root, "deploy", "bookpacer-remind.service"), encoding="utf-8"
        ).read()
        sync_unit = open(
            os.path.join(root, "deploy", "bookpacer-sync.service"), encoding="utf-8"
        ).read()
        self.assertIn("21:00:00 America/Chicago", timer)
        self.assertIn("bookpacer-remind.service", timer)
        for unit in (remind_unit, sync_unit):
            self.assertIn("EnvironmentFile=/srv/bookpacer/env", unit)
            self.assertIn("WorkingDirectory=/srv/bookpacer", unit)
            self.assertIn("User=bookpacer", unit)
        self.assertIn("bookpacer.remind", remind_unit)
        self.assertIn("bookpacer.hardcover_sync", sync_unit)


if __name__ == "__main__":
    unittest.main()
