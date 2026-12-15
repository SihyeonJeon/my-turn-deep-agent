import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class ListOutputTest(unittest.TestCase):
    def test_readable_list_and_json(self):
        repo = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            opened = {"status": "new", "key": "task", "title": "표지 검토",
                      "source": {"quote": "표지를 검토해 주세요."}}
            for topic, label, item in (
                ("exhibit", "천문 전시", opened),
                ("map", "표지 지도", {**opened, "status": "done"}),
            ):
                job = state / "jobs" / topic
                (job / "events").mkdir(parents=True)
                (job / "items").mkdir()
                (job / "events/20270215T0000-report.json").write_text(json.dumps({"job_label": label}))
                (job / "items/task.json").write_text(json.dumps(item))
            command = [sys.executable, "task_ledger.py", "--state", str(state), "list"]
            plain = subprocess.check_output(command, cwd=repo, text=True, timeout=20)
            self.assertEqual(plain, "천문 전시\n- 표지 검토\n  “표지를 검토해 주세요.”\n\n"
                                    "표지 지도\n열린 항목 없음\n")
            structured = subprocess.check_output([*command, "--json"], cwd=repo, text=True, timeout=20)
            self.assertEqual(json.loads(structured), {"exhibit": [opened], "map": []})


if __name__ == "__main__":
    unittest.main()
