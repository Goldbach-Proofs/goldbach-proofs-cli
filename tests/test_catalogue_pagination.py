import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from goldbach_cli.catalogue import list_tasks


class TaskPaginationTests(unittest.TestCase):
    @patch("goldbach_cli.catalogue.load_public_json")
    def test_moving_task_does_not_consume_the_limit_or_revisit_an_offset(self, load):
        first = [{"id": f"task-{i}", "reported_users": 0} for i in range(100)]
        load.side_effect = [
            {"available": 103, "tasks": first},
            {"available": 103, "tasks": [{"id": "task-99", "reported_users": 1}, {"id": "task-100"}]},
            {"available": 103, "tasks": [{"id": "task-101"}]},
        ]

        result = list_tasks("goldbach", 102, ready_only=True)

        self.assertEqual([task["id"] for task in result["tasks"]], [f"task-{i}" for i in range(102)])
        self.assertEqual(result["tasks"][99]["reported_users"], 1)
        queries = [parse_qs(urlsplit(call.args[1]).query) for call in load.call_args_list]
        self.assertEqual([(q["limit"][0], q.get("offset", ["0"])[0]) for q in queries],
                         [("100", "0"), ("2", "100"), ("1", "102")])
        self.assertTrue(all(q["ready_only"] == ["1"] for q in queries))
        self.assertEqual(result["available"], 103)

    @patch("goldbach_cli.catalogue.load_public_json")
    def test_shrinking_live_queue_can_return_fewer_unique_tasks(self, load):
        first = [{"id": f"task-{i}"} for i in range(100)]
        load.side_effect = [
            {"available": 105, "tasks": first},
            {"available": 101, "tasks": [first[-1]]},
        ]

        result = list_tasks("goldbach", 105)

        self.assertEqual(result["tasks"], first)
        self.assertEqual(result["available"], 101)
        self.assertEqual(load.call_count, 2)
