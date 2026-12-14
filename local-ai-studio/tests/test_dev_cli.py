"""dev_cli.py の結果表示JSONがASCIIのみになることのテスト。

cp932コンソールでも表示で落ちないよう、ensure_ascii=True化（ee1b13f）を
実挙動で固定する。日本語を含む応答でも標準出力・標準エラーが
ASCIIのみで、JSONとして元の値へ戻ることを確認する。
"""
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dev_cli  # noqa: E402


class _FakeResponse(io.StringIO):
    """urlopenの戻り値（with文で使えるJSON応答）の代わり。"""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _run_cli(argv, payload):
    """API応答を差し替えてdev_cli.main()を実行し、(終了コード, 標準出力, 標準エラー)を返す。"""
    def fake_urlopen(req, timeout=30):
        return _FakeResponse(json.dumps(payload, ensure_ascii=False))

    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, {'LOCALAI_API_KEY': 'test-key'}), \
            mock.patch.object(sys, 'argv', argv), \
            mock.patch.object(dev_cli.urllib.request, 'urlopen', fake_urlopen), \
            redirect_stdout(out), redirect_stderr(err):
        code = dev_cli.main()
    return code, out.getvalue(), err.getvalue()


class DevCliAsciiJsonTest(unittest.TestCase):
    def test_result_json_is_ascii_only(self):
        payload = {'status': 'ok', 'message': '日本語～の応答'}
        code, out, _ = _run_cli(['dev_cli.py', 'health'], payload)
        self.assertEqual(code, 0)
        self.assertTrue(out.isascii(), out)
        self.assertEqual(json.loads(out), payload)

    def test_wait_progress_json_is_ascii_only(self):
        payload = {'id': 'job1', 'status': 'needs_review', 'stage': '確認待ち～'}
        code, out, err = _run_cli(
            ['dev_cli.py', 'submit', '目標', '--wait'], payload)
        self.assertEqual(code, 0)
        self.assertTrue(err.isascii(), err)
        self.assertTrue(out.isascii(), out)
        self.assertEqual(json.loads(out), payload)


if __name__ == '__main__':
    unittest.main()
