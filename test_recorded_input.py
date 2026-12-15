import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class RecordedInputTest(unittest.TestCase):
    def test_delayed_withdrawal_is_skipped_after_notice(self):
        repo = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            events = root / "events"
            shutil.copytree(repo / "sample-week/events", events)
            withdrawal = events / "06-withdrawal.json"
            source = withdrawal.read_text()
            self.assertEqual(source.count('"at": "2027-02-16T11:10:00+09:00"'), 1)
            withdrawal.write_text(source.replace('"at": "2027-02-16T11:10:00+09:00"',
                                                 '"at": "2027-02-16T11:40:00+09:00"'))
            state = root / "state"
            env = {key: value for key, value in os.environ.items() if not key.endswith("_API_KEY")}
            result = subprocess.run([sys.executable, "task_ledger.py", "--state", str(state),
                                     "recorded", str(events), "--tapes", "sample-week/proposals"],
                                    cwd=repo, env=env, text=True, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 3, result.stderr + result.stdout)
            self.assertIn("02/16 11:30 · 바람골 표지 지도 · 알림 기록", result.stdout)
            self.assertIn("02/16 11:40 · 바람골 표지 지도 · 녹화본에 없는 입력 · 모델 호출이 필요합니다\n"
                          "  바뀐 입력은 live 명령으로 실행하세요: task_ledger.py --state <폴더> live <이벤트 폴더>",
                          result.stdout)
            for later in ("02/19 15:40", "02/20 10:15"):
                self.assertIn(f"{later} · 바람골 표지 지도 · 녹화본에 없는 입력", result.stdout)
            self.assertIn("녹화본에 없는 입력 3건\n\n2027-02-21 · 남은 일", result.stdout)
            self.assertIn("02/21 09:00 · 종이숲 소리 기록 · 알림 기록", result.stdout)
            item = state / "jobs/windmap/items/approve-reverse-photo-use.json"
            self.assertNotIn(json.loads(item.read_text())["status"], {"done", "dropped"})


if __name__ == "__main__":
    unittest.main()
