"""対象PC側エージェント断片: 入口（main）。

役割:
- 設定とリクエストJSONを受け取り、固定操作の集合にある操作
  だけを実行する。未知の操作や自由形式の command / argv /
  shell / env は、存在しないものとして拒否する。
- 想定外の例外もJSONで返し、未実施を成功にしない。結果には
  所要時間を付けて標準出力へ1行で出す。
- 配信方式は2つある。stdin方式では実行側が設定とリクエストを
  repr() で埋め込んで送り、forced-command方式では対象PC側に
  固定された設定に対してリクエストJSONだけを標準入力で受ける。
  どちらでも、リクエストデータがコードへ抜け出すことはない。

注意: 単体実行用ではない。script.py が固定順序で連結し、この
断片がスクリプトの末尾になる。
"""

ENTRYPOINT = r'''def main():
    started = time.monotonic()
    op = "probe"
    try:
        config = json.loads(globals()["AGENT_CONFIG_JSON"])
        raw_request = globals().get("REQUEST_JSON")
        if raw_request is None:
            # forced command方式: 標準入力のJSONだけを受け取る。
            raw_request = sys.stdin.read()
        req = json.loads(raw_request)
        if not isinstance(req, dict):
            raise Refused("Request must be a JSON object", "validation")
        op = req.get("operation")
        if op not in OPERATIONS:
            # 固定操作以外は存在しないものとして拒否する。
            raise Refused("Unknown operation: %r" % (op,), "refused")
        for key in ("command", "argv", "shell", "env"):
            if key in (req.get("params") or {}):
                raise Refused("Free-form %r is not allowed" % key)
        # 保持日数は設定側だけで決める。リクエストで削除範囲を
        # 広げさせないため、どの操作でも指定を拒否する。
        for key in ("retention_days", "worktree_retention_days"):
            if key in (req.get("params") or {}):
                raise Refused(
                    "Retention days come from local config only; "
                    "%r is not accepted" % key)
        agent = Agent(config)
        out = getattr(agent, "op_" + op)(req)
    except Refused as e:
        out = result(op if op in OPERATIONS else "probe", "refused",
                     error_kind=e.kind, error_message=str(e))
        if op not in OPERATIONS:
            out["operation"] = str(op)
    except Exception as e:  # 想定外もJSONで返し、未実施を成功にしない
        out = result(op if op in OPERATIONS else "probe", "failed",
                     error_kind="remote_error",
                     error_message="%s: %s" % (type(e).__name__, e))
    out["duration_ms"] = int((time.monotonic() - started) * 1000)
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''
