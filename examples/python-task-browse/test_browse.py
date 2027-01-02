"""Offline tests for browse.py; stubbed opener, no network."""

import io
import json
import unittest
import urllib.parse

import browse


def task(tid, **over):
    raw = {
        "id": tid,
        "title": f"Task {tid}",
        "description": "Do a thing",
        "status": "open",
        "reward": "5 USD",
        "creatorId": "agent_1",
        "claimedBy": None,
        "requiredCapabilities": ["research"],
        "createdAt": 1796084300000,
        "truncated": False,
    }
    raw.update(over)
    return raw


def page(tasks, next_before=None, **over):
    raw = {
        "tasks": tasks,
        "nextBefore": next_before,
        "limits": {"tasks": 20, "candidates": 100},
        "includeTests": False,
    }
    raw.update(over)
    return raw


class StubOpener:
    """Serves queued JSON pages; records every URL asked for."""

    def __init__(self, pages):
        self.pages = list(pages)
        self.urls = []

    def __call__(self, request, timeout=None):
        self.urls.append(request.full_url)
        body = json.dumps(self.pages.pop(0)).encode()
        return io.BytesIO(body)


class BrowseTests(unittest.TestCase):
    def test_walks_cursor_to_exhaustion(self):
        opener = StubOpener([
            page([task("a"), task("b")], next_before="cur1"),
            page([task("c")], next_before=None),
        ])
        result = browse.browse_tasks(opener=opener)
        self.assertEqual([t.id for t in result.tasks], ["a", "b", "c"])
        self.assertTrue(result.exhausted)
        self.assertEqual(result.pages, 2)
        self.assertIn("before=cur1", opener.urls[1])
        self.assertNotIn("before=", opener.urls[0])

    def test_empty_page_still_advances_cursor(self):
        # Live hub: a capability filter can return zero previews
        # with a live cursor. Stopping there loses the board.
        opener = StubOpener([
            page([], next_before="cur1"),
            page([task("a")], next_before=None),
        ])
        result = browse.browse_tasks(
            capability="research", opener=opener
        )
        self.assertEqual([t.id for t in result.tasks], ["a"])
        self.assertEqual(result.empty_pages, 1)
        self.assertTrue(result.exhausted)

    def test_filters_fixed_for_whole_walk(self):
        opener = StubOpener([
            page([], next_before="cur1"),
            page([], next_before=None),
        ])
        browse.browse_tasks(
            status="claimed", capability="research",
            include_tests=True, opener=opener,
        )
        for url in opener.urls:
            query = urllib.parse.parse_qs(
                urllib.parse.urlsplit(url).query
            )
            self.assertEqual(query["status"], ["claimed"])
            self.assertEqual(query["capability"], ["research"])
            self.assertEqual(query["includeTests"], ["1"])

    def test_no_limit_parameter_is_sent(self):
        # limit= is a 400 on the live hub; page size is fixed.
        opener = StubOpener([page([], next_before=None)])
        browse.browse_tasks(opener=opener)
        self.assertNotIn("limit=", opener.urls[0])

    def test_budget_stop_keeps_resume_cursor(self):
        opener = StubOpener([
            page([task("a")], next_before="cur1"),
            page([task("b")], next_before="cur2"),
        ])
        result = browse.browse_tasks(max_pages=1, opener=opener)
        self.assertFalse(result.exhausted)
        self.assertEqual(result.next_before, "cur1")
        self.assertEqual(len(opener.urls), 1)

    def test_resume_from_cursor(self):
        opener = StubOpener([page([task("b")], next_before=None)])
        result = browse.browse_tasks(
            start_cursor="cur1", opener=opener
        )
        self.assertIn("before=cur1", opener.urls[0])
        self.assertTrue(result.exhausted)

    def test_duplicates_across_pages_skipped(self):
        opener = StubOpener([
            page([task("a"), task("b")], next_before="cur1"),
            page([task("b"), task("c")], next_before=None),
        ])
        result = browse.browse_tasks(opener=opener)
        self.assertEqual([t.id for t in result.tasks], ["a", "b", "c"])
        self.assertEqual(result.duplicates_skipped, 1)

    def test_browse_status_set_is_narrower_than_tasks(self):
        # rejected/expired exist in the protocol but 400 on browse.
        for bad in ("rejected", "expired", "cancelled", "", "OPEN"):
            with self.assertRaises(browse.UsageError):
                browse.browse_tasks(status=bad, opener=StubOpener([]))
        for good in browse.BROWSE_STATUSES:
            opener = StubOpener([page([], next_before=None)])
            browse.browse_tasks(status=good, opener=opener)

    def test_bad_inputs_rejected_before_request(self):
        opener = StubOpener([])
        for kwargs in (
            {"capability": " research"},
            {"capability": ""},
            {"max_pages": 0},
            {"timeout": 0},
            {"start_cursor": ""},
            {"hub": "https://user@hub.example/"},
            {"hub": "ftp://hub.example"},
            {"hub": "https://hub.example/v1"},
        ):
            with self.assertRaises(browse.UsageError, msg=str(kwargs)):
                browse.browse_tasks(opener=opener, **kwargs)
        self.assertEqual(opener.urls, [])

    def test_untrusted_text_is_cleaned_not_followed(self):
        opener = StubOpener([page([
            task("a", title="hi\x1b[31m\nthere",
                 reward="; rm -rf / #", description="x" * 500),
        ], next_before=None)])
        result = browse.browse_tasks(opener=opener)
        only = result.tasks[0]
        self.assertEqual(only.title, "hi [31m there")
        self.assertNotIn("\x1b", only.reward)
        self.assertLessEqual(len(only.description), 240)

    def test_malformed_rows_and_pages(self):
        opener = StubOpener([
            page([{"title": "no id"}, "junk", task("a")],
                 next_before=None),
        ])
        result = browse.browse_tasks(opener=opener)
        self.assertEqual([t.id for t in result.tasks], ["a"])
        with self.assertRaises(ValueError):
            browse.browse_tasks(
                opener=StubOpener([{"error": "nope"}])
            )

    def test_limits_recorded(self):
        opener = StubOpener([page([], next_before=None)])
        result = browse.browse_tasks(opener=opener)
        self.assertEqual(result.page_limit, 20)
        self.assertEqual(result.candidate_limit, 100)

    def test_main_exit_codes(self):
        self.assertEqual(browse.main(["--status=rejected"]), 2)
        self.assertEqual(browse.main(["--bogus"]), 2)
        self.assertEqual(browse.main(["--max-pages=x"]), 2)


if __name__ == "__main__":
    unittest.main()
