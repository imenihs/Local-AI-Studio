"""tools/run_logged.py (日時付き日次ログ) のテスト。"""
import re
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import run_logged  # noqa: E402

STAMP = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2} ')


class DailyLogTest(unittest.TestCase):
    def test_lines_have_timestamp_and_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = run_logged.DailyLog(tmp, 'studio')
            log.write('stdout', 'hello')
            log.write('stderr', 'oops')
            log.close()
            lines = log.current_path.read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(lines), 2)
            self.assertRegex(lines[0], STAMP)
            self.assertTrue(lines[0].endswith('[stdout] hello'))
            self.assertTrue(lines[1].endswith('[stderr] oops'))
            self.assertEqual(log.current_path.name,
                             f'studio-{date.today().isoformat()}.log')

    def test_append_not_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            for text in ('first', 'second'):
                log = run_logged.DailyLog(tmp, 'studio')
                log.write('stdout', text)
                log.close()
            path = Path(tmp) / f'studio-{date.today().isoformat()}.log'
            self.assertEqual(len(path.read_text(encoding='utf-8').splitlines()), 2)

    def test_date_change_switches_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = run_logged.DailyLog(tmp, 'ollama-11434')
            tz = timezone(timedelta(hours=9))
            log.write('stdout', 'day1',
                      moment=datetime(2026, 12, 13, 23, 59, tzinfo=tz))
            log.write('stdout', 'day2',
                      moment=datetime(2026, 12, 14, 0, 1, tzinfo=tz))
            log.close()
            day1 = Path(tmp) / 'ollama-11434-2026-12-13.log'
            day2 = Path(tmp) / 'ollama-11434-2026-12-14.log'
            self.assertIn('day1', day1.read_text(encoding='utf-8'))
            self.assertIn('day2', day2.read_text(encoding='utf-8'))

    def test_prune_keeps_retention_and_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            today = date.today()
            old = Path(tmp) / f'studio-{(today - timedelta(days=20)).isoformat()}.log'
            recent = Path(tmp) / f'studio-{(today - timedelta(days=13)).isoformat()}.log'
            legacy = Path(tmp) / 'studio.log'
            other = Path(tmp) / f'gateway-{(today - timedelta(days=20)).isoformat()}.log'
            for path in (old, recent, legacy, other):
                path.write_text('x', encoding='utf-8')
            run_logged.DailyLog(tmp, 'studio', retention_days=14)
            self.assertFalse(old.exists())       # 保持期限切れは削除
            self.assertTrue(recent.exists())     # 14日以内は保持
            self.assertTrue(legacy.exists())     # 旧形式は勝手に消さない
            self.assertTrue(other.exists())      # 他サービスのログは対象外


class MaskAndCapTest(unittest.TestCase):
    def _read(self, tmp, name='studio'):
        path = Path(tmp) / f'{name}-{date.today().isoformat()}.log'
        return path.read_text(encoding='utf-8')

    def test_secrets_are_masked_but_identifiers_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = run_logged.DailyLog(tmp, 'studio')
            log.write('stdout', 'GET /api?token=abc123secret&next=/home 200')
            log.write('stdout', 'Authorization: Bearer abcdefgh12345678')
            log.write('wrapper', '開始: app --api-key mysecretvalue --port 8000')
            log.write('stdout', 'job 021b414abcdef failed sk-abcdefgh12345678xyz')
            log.close()
            text = self._read(tmp)
            for secret in ('abc123secret', 'abcdefgh12345678',
                           'mysecretvalue', 'sk-abcdefgh12345678xyz'):
                self.assertNotIn(secret, text)
            self.assertIn('token=<redacted>&next=/home', text)
            self.assertIn('--api-key <redacted> --port 8000', text)
            self.assertIn('021b414abcdef', text)  # 識別子は壊さない

    def test_long_line_is_truncated_with_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = run_logged.DailyLog(tmp, 'studio', max_line_chars=10)
            log.write('stdout', 'x' * 25)
            log.close()
            text = self._read(tmp)
            self.assertIn('x' * 10 + '…<truncated 15 chars>', text)
            self.assertNotIn('x' * 11, text)

    def test_size_rotation_and_prune_of_rotated(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = run_logged.DailyLog(tmp, 'studio', max_bytes=200)
            for i in range(10):
                log.write('stdout', f'line-{i} ' + 'y' * 40)
            log.close()
            today = date.today().isoformat()
            rotated = Path(tmp) / f'studio-{today}.1.log'
            self.assertTrue(rotated.exists())
            self.assertIn('line-0', rotated.read_text(encoding='utf-8'))
            self.assertIn('line-9', self._read(tmp))
            # 退避分も保持期限で掃除される。
            old = Path(tmp) / f'studio-{(date.today() - timedelta(days=20)).isoformat()}.2.log'
            old.write_text('x', encoding='utf-8')
            run_logged.DailyLog(tmp, 'studio', retention_days=14)
            self.assertFalse(old.exists())


class RunTest(unittest.TestCase):
    def test_run_records_output_and_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            code = run_logged.run(
                tmp, 'studio',
                [sys.executable, '-c',
                 'import sys; print("out"); print("err", file=sys.stderr);'
                 ' sys.exit(3)'])
            self.assertEqual(code, 3)
            text = (Path(tmp) / f'studio-{date.today().isoformat()}.log'
                    ).read_text(encoding='utf-8')
            for line in text.splitlines():
                self.assertRegex(line, STAMP)
            self.assertIn('[stdout] out', text)
            self.assertIn('[stderr] err', text)
            self.assertIn('開始:', text)
            self.assertIn('終了: exit code 3', text)

    def test_run_missing_command_is_logged(self):
        with tempfile.TemporaryDirectory() as tmp:
            code = run_logged.run(tmp, 'studio', ['no-such-command-xyz'])
            self.assertEqual(code, 1)
            text = (Path(tmp) / f'studio-{date.today().isoformat()}.log'
                    ).read_text(encoding='utf-8')
            self.assertIn('起動失敗:', text)


if __name__ == '__main__':
    unittest.main()
