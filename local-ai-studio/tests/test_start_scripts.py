"""起動スクリプトの静的テスト。

Windows実機でしか動かないPowerShellのため、ここでは
「run_logged.pyラッパー経由でも起動確認・停止が成立する形か」を
ソース上で検証する。実機確認は docs/管理/動作確認.md 側で管理する。
"""
import subprocess
import sys
import tempfile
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


    def test_no_explorer_auto_open_on_failure(self):
        # 起動失敗でログフォルダ(Explorer)を勝手に開かない。
        # 結果は通知+startup.log+ログ場所表示で伝える(CLAUDE.md)。
        studio = Path(__file__).resolve().parent.parent
        for name in ('start.bat', 'stop.bat'):
            src = (studio / name).read_text(encoding='utf-8')
            self.assertNotIn('explorer.exe', src.lower(), name)
        # ルート側は候補環境(selfのみ複製)では無いことがあるため、
        # 実リポジトリで実行されるときだけ検証する。
        project = studio.parent
        for name in ('start.bat', 'setup.bat', 'stop.bat', 'reboot.bat'):
            path = project / name
            if path.is_file():
                self.assertNotIn('explorer.exe',
                                 path.read_text(encoding='utf-8').lower(),
                                 name)

    def test_startup_result_shows_version_from_single_source(self):
        # 起動通知/startup.logのバージョンは studio/version.py の
        # APP_VERSION から読み、スクリプト側に固定値を持たない。
        src = read('show_startup_result.ps1')
        self.assertIn('version.py', src)
        self.assertIn('APP_VERSION', src)
        self.assertNotRegex(src, r'\bv[0-9]+\.[0-9]+\.[0-9]+\b')
        studio = Path(__file__).resolve().parent.parent
        for name in ('start.bat', 'stop.bat'):
            bat = (studio / name).read_text(encoding='utf-8')
            self.assertNotRegex(bat, r'\bv[0-9]+\.[0-9]+\.[0-9]+\b', name)

    @unittest.skipUnless(sys.platform == 'win32', 'PowerShell が無い')
    def test_only_a_real_start_is_logged_with_the_version(self):
        # 起動済みで何もしなかったのに、新しい版で起動したと記録しない。
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp) / 'app' / 'tools'
            (tools.parent / 'studio').mkdir(parents=True)
            tools.mkdir()
            (tools.parent / 'studio' / 'version.py').write_text(
                "APP_VERSION = '9.8.7'\n", encoding='utf-8')
            script = tools / 'show_startup_result.ps1'
            # 記録のところまでを動かす。通知は出さない。
            script.write_text(read(script.name).split(
                'Write-Host $Message')[0], encoding='utf-8-sig')
            for status in ('ok', 'running'):
                subprocess.run([
                    'powershell.exe', '-NoProfile', '-ExecutionPolicy',
                    'Bypass', '-File', str(script), '-Status', status,
                    '-Message', 'M'], check=True, capture_output=True,
                    timeout=60)
            lines = (Path(tmp) / 'runtime' / 'logs' / 'startup.log'
                     ).read_text(encoding='utf-8-sig').splitlines()
        self.assertTrue(lines[0].endswith('[ok] M (version 9.8.7)'), lines)
        self.assertTrue(lines[1].endswith('[running] M'), lines)

    def test_unknown_options_and_no_pause(self):
        # 未知引数で起動/停止せず明示エラーにし、--no-pause整合を保つ。
        studio = Path(__file__).resolve().parent.parent
        inner_start = (studio / 'start.bat').read_text(encoding='utf-8')
        self.assertIn('takes no options', inner_start)
        self.assertIn('LOCALAI_NO_PAUSE', inner_start)
        inner_stop = (studio / 'stop.bat').read_text(encoding='utf-8')
        self.assertIn('--no-pause', inner_stop)
        self.assertIn('Usage:', inner_stop)
        project = studio.parent
        checks = {
            'start.bat': ('Usage: start.bat', 'LOCALAI_NO_PAUSE'),
            'setup.bat': ('--no-pause', 'NO_PAUSE'),
            'stop.bat': ('Usage: stop.bat', '--no-pause'),
            'reboot.bat': ('Usage: reboot.bat', 'LOCALAI_NO_PAUSE'),
        }
        for name, needles in checks.items():
            path = project / name
            if not path.is_file():
                continue  # 候補環境(selfのみ複製)ではルート側が無い
            src = path.read_text(encoding='utf-8')
            for needle in needles:
                self.assertIn(needle, src, f'{name}: {needle}')

    def test_process_tree_helper_exists(self):
        src = read('process_tree.ps1')
        for func in ('Get-DescendantProcessId', 'Stop-ProcessTree',
                     'Test-ListenerInTree'):
            self.assertIn(f'function {func}', src)


if __name__ == '__main__':
    unittest.main()
