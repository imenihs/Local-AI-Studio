"""起動スクリプトの静的テスト。

Windows実機でしか動かないPowerShellのため、ここでは
「run_logged.pyラッパー経由でも起動確認・停止が成立する形か」を
ソース上で検証する。実機確認は docs/VERIFICATION.md 側で管理する。
"""
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / 'tools'


def read(name):
    return (TOOLS / name).read_text(encoding='utf-8')


class StartScriptsTest(unittest.TestCase):
    def test_gateway_startup_check_uses_process_tree(self):
        # listenしているのはラッパーの子なので、ラッパーPIDとの
        # OwningProcess一致で判定してはいけない (起動失敗扱いになる)。
        src = read('start-mcp-gateway.ps1')
        self.assertNotIn('-OwningProcess $process.Id', src)
        self.assertIn('Test-ListenerInTree $process.Id $port', src)

    def test_failure_paths_stop_whole_tree(self):
        # ラッパーだけ止めると子が孤児としてlistenし続ける。
        for name in ('start-mcp-gateway.ps1', 'start-studio.ps1',
                     'start-ollama.ps1'):
            src = read(name)
            self.assertIn('Stop-ProcessTree $process.Id', src, name)
            self.assertNotIn('Stop-Process -InputObject $process', src, name)

    def test_stop_targets_wrapper_and_child(self):
        src = read('stop.ps1')
        self.assertIn('run_logged', src)
        self.assertIn('Stop-ProcessTree', src)

    def test_console_output_format_is_unified(self):
        # stop/start とも [OK]/[ERROR] 接頭辞で統一し、完了行には
        # ポートまたはURLとログ場所を含める (見づらさ防止)。
        for name in ('stop.ps1', 'start-studio.ps1',
                     'start-mcp-gateway.ps1', 'start-ollama.ps1'):
            for line in read(name).splitlines():
                if 'Write-Host' in line and '$Message' not in line:
                    self.assertRegex(line, r'\[(OK|ERROR|WARN)\]', f'{name}: {line}')
        self.assertIn('[OK] Local AI Studio stopped. Port 8765 released. Logs:',
                      read('stop.ps1'))
        self.assertIn('[OK] Web and MCP gateway stopped. Port $port released. Logs:',
                      read('start-mcp-gateway.ps1'))

    def test_process_tree_helper_exists(self):
        src = read('process_tree.ps1')
        for func in ('Get-DescendantProcessId', 'Stop-ProcessTree',
                     'Test-ListenerInTree'):
            self.assertIn(f'function {func}', src)


if __name__ == '__main__':
    unittest.main()
