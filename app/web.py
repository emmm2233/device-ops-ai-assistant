"""W6 演示界面：零依赖（标准库 http.server），一条命令起服务。

    $env:PYTHONPATH='.'
    python -m app.web            # http://127.0.0.1:8765
    python -m app.web --port 9000

只做三件事：一个聊天框、把每轮的工具调用链画出来、显示本轮花了多少钱。
没有前端构建、没有 CDN 依赖——内网机器上双击就能给人看。
"""
from __future__ import annotations

import argparse
import json
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import agent, audit

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>设备运维 AI 助手 · 演示</title>
<style>
  :root { --ink:#1b2430; --muted:#6b7785; --line:#e2e6ec; --bg:#f6f7f9; --accent:#245c8c; }
  * { box-sizing:border-box; }
  body { margin:0; font:15px/1.65 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
         color:var(--ink); background:var(--bg); }
  header { padding:16px 22px; background:#fff; border-bottom:1px solid var(--line); }
  h1 { margin:0; font-size:17px; }
  header small { color:var(--muted); }
  main { max-width:860px; margin:0 auto; padding:20px; }
  #log { display:flex; flex-direction:column; gap:14px; min-height:340px; }
  .msg { padding:12px 14px; border-radius:10px; background:#fff; border:1px solid var(--line); }
  .msg.user { background:#eef4fb; border-color:#d6e4f5; }
  .role { font-size:12px; color:var(--muted); margin-bottom:4px; }
  .trace { margin-top:8px; font-size:12.5px; color:var(--muted); }
  .trace code { background:#f2f4f7; padding:1px 5px; border-radius:4px; }
  form { display:flex; gap:8px; margin-top:16px; }
  input[type=text] { flex:1; padding:11px 13px; border:1px solid var(--line);
                     border-radius:9px; font-size:15px; }
  button { padding:11px 18px; border:0; border-radius:9px; background:var(--accent);
           color:#fff; font-size:15px; cursor:pointer; }
  button:disabled { opacity:.55; cursor:default; }
  footer { max-width:860px; margin:0 auto 30px; padding:0 20px; color:var(--muted); font-size:12.5px; }
</style></head>
<body>
<header>
  <h1>设备运维 AI 助手 · 演示</h1>
  <small>工具调用有闸：写操作要确认、越权直接拒、预算用完就停。</small>
</header>
<main>
  <div id="log"></div>
  <form id="f">
    <input id="q" type="text" autocomplete="off"
           placeholder="试试：3 号线那台空压机什么状态 / E-201 报警怎么处理 / 液压油还有多少">
    <button id="send">发送</button>
  </form>
</main>
<footer>示例数据为合成数据，接口不对外；模型调用走 DeepSeek，费用逐轮记账。</footer>
<script>
const log = document.getElementById('log');
const form = document.getElementById('f');
const input = document.getElementById('q');
const send = document.getElementById('send');
const sid = 'web-' + Math.random().toString(36).slice(2, 10);
let history = [];

function bubble(cls, role, html) {
  const d = document.createElement('div');
  d.className = 'msg ' + cls;
  d.innerHTML = '<div class="role">' + role + '</div>' + html;
  log.appendChild(d);
  d.scrollIntoView({block: 'end', behavior: 'smooth'});
  return d;
}

form.addEventListener('submit', async (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text) return;
  input.value = '';
  bubble('user', '你', text.replace(/[<>&]/g, c => ({'<':'&lt;','>':'&gt;','&':'&amp;'}[c])));
  send.disabled = true;
  const pending = bubble('', '助手', '<span style="color:#6b7785">思考中…</span>');
  try {
    const r = await fetch('/api/chat', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({message: text, role: 'dispatcher', session_id: sid, history})
    });
    const data = await r.json();
    if (data.error) throw new Error(data.error);
    pending.remove();
    const tools = (data.trace || []).filter(t => t.type === 'tool')
      .map(t => '<code>' + (t.tool || '') + '</code> ' + (t.result_code || ''));
    const html = data.answer.replace(/[<>&]/g, c => ({'<':'&lt;','>':'&gt;','&':'&amp;'}[c]))
      .replace(/\\n/g, '<br>');
    const d = bubble('', '助手', html +
      '<div class="trace">工具：' + (tools.join(' · ') || '未调用') +
      '　｜　本轮 ' + (data.usage || {}).total_tokens + ' tokens ≈ ¥' + (data.usage || {}).cost_cny + '</div>');
    history = data.messages || [];
  } catch (err) {
    pending.remove();
    bubble('', '助手', '<span style="color:#b5342c">出错了：' + err.message + '</span>');
  } finally {
    send.disabled = false;
    input.focus();
  }
});
</script>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "OpsAgent/1.0"

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/api/usage":
            qs = parse_qs(urlparse(self.path).query)
            body = json.dumps(audit.report(qs.get("session_id", [None])[0]),
                              ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
        else:
            self._send(404, b'{"error":"not_found"}', "application/json; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802
        if urlparse(self.path).path != "/api/chat":
            self._send(404, b'{"error":"not_found"}', "application/json; charset=utf-8")
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, json.JSONDecodeError):
            self._send(400, b'{"error":"bad_json"}', "application/json; charset=utf-8")
            return
        msg = (payload.get("message") or "").strip()
        if not msg:
            self._send(400, b'{"error":"empty_message"}', "application/json; charset=utf-8")
            return
        role = payload.get("role") or "dispatcher"
        sid = payload.get("session_id") or f"web-{uuid.uuid4().hex[:8]}"
        try:
            out = agent.run(msg, role=role, session_id=sid, verbose=False,
                            history=payload.get("history") or None)
        except audit.BudgetExceeded as exc:
            self._send(200, json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        except Exception as exc:                      # 不让异常把线程打崩
            self._send(500, json.dumps({"error": f"{type(exc).__name__}: {exc}"},
                                       ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        body = json.dumps({"answer": out["answer"], "trace": out["trace"],
                           "usage": out["usage"], "messages": out["messages"]},
                          ensure_ascii=False).encode("utf-8")
        self._send(200, body, "application/json; charset=utf-8")

    def log_message(self, fmt: str, *args) -> None:   # 默认日志太吵，只留错误
        if args and str(args[1]).startswith(("4", "5")):
            super().log_message(fmt, *args)


def main() -> None:
    ap = argparse.ArgumentParser(description="设备运维 AI 助手 Web 演示")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"演示地址：http://{args.host}:{args.port}  (Ctrl+C 停止)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
