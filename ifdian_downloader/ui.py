from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .cli import (
    DEFAULT_PER_PAGE,
    IfdianClient,
    build_filename,
    download_file,
    embed_cover_art,
    load_dotenv,
    metadata_target,
    parse_post,
    sanitize_filename,
    write_metadata,
)


@dataclass
class JobState:
    """UI 页面轮询展示的下载任务状态。"""

    running: bool = False
    started_at: float = 0
    finished_at: float = 0
    album_title: str = ""
    total_seen: int = 0
    total_handled: int = 0
    error: str = ""
    logs: list[str] = field(default_factory=list)


class AppState:
    """整个 UI 服务共享的状态。

    这个小工具只在本机使用，所以用内存保存专辑缓存和当前任务就够了。
    """

    def __init__(self, cwd: Path):
        # UI 和 CLI 一样，都从项目根目录的 .env 读取登录信息。
        load_dotenv(cwd / ".env")
        self.cwd = cwd
        self.output_dir = cwd / "downloads"
        self.token = os.getenv("IFDIAN_AUTH_TOKEN", "")
        self.user_id = os.getenv("IFDIAN_USER_ID", "")
        self.client = IfdianClient(self.token) if self.token else None
        self.albums_cache: list[dict[str, Any]] | None = None
        self.lock = threading.Lock()
        self.job = JobState()

    def require_client(self) -> IfdianClient:
        """确保 .env 配好了 token/user_id，并返回 API 客户端。"""

        if not self.token:
            raise RuntimeError("Missing IFDIAN_AUTH_TOKEN in .env")
        if not self.user_id:
            raise RuntimeError("Missing IFDIAN_USER_ID in .env")
        if not self.client:
            self.client = IfdianClient(self.token)
        return self.client

    def albums(self) -> list[dict[str, Any]]:
        """获取专辑列表。第一次请求接口，后续直接用缓存。"""

        if self.albums_cache is None:
            client = self.require_client()
            albums = client.get_albums(user_id=self.user_id, per_page=DEFAULT_PER_PAGE)
            self.albums_cache = [asdict(album) for album in albums]
        return self.albums_cache

    def append_log(self, message: str) -> None:
        """追加下载日志，只保留最近 300 行，避免页面越跑越重。"""

        with self.lock:
            self.job.logs.append(message)
            self.job.logs = self.job.logs[-300:]


STATE: AppState
SERVER: ThreadingHTTPServer


def main() -> int:
    """启动本地 HTTP 服务。"""

    args = parse_args()
    global SERVER, STATE
    STATE = AppState(Path.cwd())
    SERVER = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{SERVER.server_port}"
    print(f"UI running at {url}")
    if args.open:
        webbrowser.open(url)
    try:
        SERVER.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    return 0


def parse_args() -> argparse.Namespace:
    """UI 服务本身的启动参数。"""

    parser = argparse.ArgumentParser(description="Run the local ifdian downloader UI.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="Open the UI in the default browser.")
    return parser.parse_args()


class Handler(BaseHTTPRequestHandler):
    """处理浏览器发来的 HTTP 请求。

    这个项目没有引入 Flask/FastAPI，直接用 Python 标准库的 http.server，
    好处是依赖少，坏处是路由要自己写几个 if。
    """

    def do_GET(self) -> None:
        """处理页面和查询接口。"""

        parsed = urllib.parse.urlparse(self.path)
        try:
            if parsed.path == "/":
                self.send_html(INDEX_HTML)
            elif parsed.path == "/api/state":
                self.send_json(
                    {
                        "ready": bool(STATE.token and STATE.user_id),
                        "user_id": STATE.user_id,
                        "output_dir": str(STATE.output_dir),
                        "albums": STATE.albums() if STATE.token and STATE.user_id else [],
                    }
                )
            elif parsed.path == "/api/posts":
                query = urllib.parse.parse_qs(parsed.query)
                self.send_json({"posts": preview_posts(query)})
            elif parsed.path == "/api/job":
                with STATE.lock:
                    self.send_json(asdict(STATE.job))
            else:
                self.send_error(404)
        except Exception as exc:
            self.send_json({"error": str(exc)}, status=500)

    def do_POST(self) -> None:
        """处理下载启动请求。"""

        parsed = urllib.parse.urlparse(self.path)
        try:
            if parsed.path == "/api/download":
                data = self.read_json()
                start_download(data)
                self.send_json({"ok": True})
            elif parsed.path == "/api/shutdown":
                shutdown_server()
                self.send_json({"ok": True})
            else:
                self.send_error(404)
        except Exception as exc:
            self.send_json({"error": str(exc)}, status=500)

    def log_message(self, format: str, *args: Any) -> None:
        # 关闭 http.server 默认访问日志，避免终端被每秒轮询刷屏。
        return

    def read_json(self) -> dict[str, Any]:
        """读取 POST 请求体里的 JSON。"""

        length = int(self.headers.get("content-length", "0") or "0")
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def send_html(self, value: str) -> None:
        """返回 HTML 页面。"""

        body = value.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, value: dict[str, Any], status: int = 200) -> None:
        """返回 JSON 数据。"""

        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def preview_posts(query: dict[str, list[str]]) -> list[dict[str, Any]]:
    """预览某个专辑里会下载哪些音频。"""

    album_id = first(query, "album_id")
    title_filter = first(query, "title")
    limit = parse_int(first(query, "limit"), 0)
    if not album_id:
        return []
    posts = []
    for raw_posts in STATE.require_client().iter_album_posts(album_id):
        for raw_post in raw_posts:
            post = parse_post(raw_post)
            if title_filter and title_filter not in post.title:
                continue
            if not post.audio_url:
                continue
            posts.append(post_to_json(post))
            if limit and len(posts) >= limit:
                return posts
    return posts


def start_download(data: dict[str, Any]) -> None:
    """启动一个后台下载任务。

    浏览器请求不能一直卡住等下载结束，所以这里开线程后台跑，
    页面再通过 /api/job 每秒查询进度。
    """

    with STATE.lock:
        if STATE.job.running:
            raise RuntimeError("A download is already running")
        album_id = str(data.get("album_id") or "")
        album_title = str(data.get("album_title") or "")
        if not album_id:
            raise RuntimeError("Choose an album first")
        STATE.job = JobState(running=True, started_at=time.time(), album_title=album_title)

    thread = threading.Thread(target=download_worker, args=(data,), daemon=True)
    thread.start()


def shutdown_server() -> None:
    """优雅关闭本地服务。

    shutdown() 不能在当前请求线程里直接调用，否则会卡住；
    所以开一个很短的后台线程，让响应先返回给浏览器，再关闭服务。
    """

    with STATE.lock:
        if STATE.job.running:
            raise RuntimeError("下载还在进行中，请完成后再退出")

    def stop_later() -> None:
        time.sleep(0.2)
        SERVER.shutdown()

    threading.Thread(target=stop_later, daemon=True).start()


def download_worker(data: dict[str, Any]) -> None:
    """后台下载线程的主体逻辑。"""

    album_id = str(data.get("album_id") or "")
    album_title = str(data.get("album_title") or album_id)
    title_filter = str(data.get("title") or "")
    limit = parse_int(str(data.get("limit") or ""), 0)
    naming = str(data.get("naming") or "date-title")
    force = bool(data.get("force"))
    no_cover = bool(data.get("no_cover"))
    write_meta = bool(data.get("write_metadata"))
    output_dir = STATE.output_dir / sanitize_filename(album_title)
    cover_cache: dict[str, tuple[bytes, str] | None] = {}

    try:
        STATE.append_log(f"start: {album_title}")
        for raw_posts in STATE.require_client().iter_album_posts(album_id):
            for raw_post in raw_posts:
                post = parse_post(raw_post)
                with STATE.lock:
                    STATE.job.total_seen += 1
                if title_filter and title_filter not in post.title:
                    continue
                if not post.audio_url:
                    STATE.append_log(f"skip no audio: {post.title}")
                    continue
                if limit and current_handled() >= limit:
                    # 用户填了数量限制时，到数就正常结束。
                    finish_job()
                    return

                filename = build_filename(post, naming)
                target = output_dir / filename
                output_dir.mkdir(parents=True, exist_ok=True)

                if target.exists() and target.stat().st_size > 0 and not force:
                    STATE.append_log(f"skip existing: {target}")
                else:
                    STATE.append_log(f"download: {target}")
                    download_file(post.audio_url, target, STATE.token, 60)
                    if write_meta:
                        write_metadata(metadata_target(output_dir, target), post)

                if not no_cover:
                    embed_cover_art(target, post, STATE.token, 60, cover_cache)
                with STATE.lock:
                    STATE.job.total_handled += 1
        finish_job()
    except Exception as exc:
        with STATE.lock:
            STATE.job.running = False
            STATE.job.finished_at = time.time()
            STATE.job.error = str(exc)
        STATE.append_log(f"error: {exc}")


def current_handled() -> int:
    """安全读取已处理数量。"""

    with STATE.lock:
        return STATE.job.total_handled


def finish_job() -> None:
    """把任务标记为完成。"""

    with STATE.lock:
        STATE.job.running = False
        STATE.job.finished_at = time.time()
        STATE.job.logs.append(
            f"finished: seen {STATE.job.total_seen}, handled {STATE.job.total_handled}"
        )


def post_to_json(post: Any) -> dict[str, Any]:
    """把 Post 转成浏览器需要展示的 JSON。"""

    return {
        "title": post.title,
        "filename": build_filename(post, "date-title"),
        "duration": post.duration,
        "publish_time": post.publish_time,
        "cover_url": post.cover_url,
    }


def first(query: dict[str, list[str]], key: str) -> str:
    """从 parse_qs 的结果里取第一个值。"""

    values = query.get(key) or [""]
    return values[0]


def parse_int(value: str, default: int) -> int:
    """把字符串转成整数；失败时给默认值。"""

    try:
        return int(value)
    except (TypeError, ValueError):
        return default


INDEX_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>ifdian audio downloader</title>
  <style>
    /* 页面样式：尽量做成工具界面，左侧专辑，右侧预览和日志。 */
    :root {
      color-scheme: light dark;
      --bg: #f5f5f2;
      --panel: #ffffff;
      --text: #22231f;
      --muted: #6d7069;
      --line: #d9dcd2;
      --accent: #1b6f6a;
      --accent-2: #b4422f;
      --hover: #eef3ec;
      --shadow: 0 1px 2px rgb(0 0 0 / 8%);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #191b18;
        --panel: #232620;
        --text: #f1f1eb;
        --muted: #a8ada1;
        --line: #393d35;
        --accent: #5ab3aa;
        --accent-2: #d06a55;
        --hover: #2d332b;
        --shadow: none;
      }
    }
    * { box-sizing: border-box; }
    body { margin: 0; background: var(--bg); color: var(--text); font-size: 14px; }
    header {
      height: 56px; display: flex; align-items: center; justify-content: space-between;
      padding: 0 18px; border-bottom: 1px solid var(--line); background: var(--panel);
    }
    h1 { font-size: 17px; margin: 0; font-weight: 650; letter-spacing: 0; }
    .status { color: var(--muted); font-size: 13px; }
    main {
      display: grid; grid-template-columns: minmax(280px, 360px) minmax(0, 1fr);
      min-height: calc(100vh - 56px);
    }
    aside { border-right: 1px solid var(--line); background: var(--panel); min-width: 0; }
    .content { min-width: 0; display: grid; grid-template-rows: auto 1fr 220px; }
    .toolbar, .options { padding: 14px; border-bottom: 1px solid var(--line); }
    .toolbar { display: grid; gap: 10px; }
    .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
    label { color: var(--muted); font-size: 12px; display: grid; gap: 5px; }
    input, select, button {
      height: 34px; border: 1px solid var(--line); border-radius: 6px;
      background: var(--panel); color: var(--text); padding: 0 10px; font: inherit;
    }
    input[type="checkbox"] { width: 16px; height: 16px; padding: 0; }
    input[type="number"] { width: 82px; }
    button { cursor: pointer; font-weight: 600; }
    button.primary { background: var(--accent); color: white; border-color: var(--accent); }
    button.secondary { color: var(--accent); }
    button.danger { color: var(--accent-2); }
    button:disabled { opacity: .5; cursor: not-allowed; }
    .album-list { height: calc(100vh - 190px); overflow: auto; }
    .album {
      width: 100%; min-height: 46px; display: grid; grid-template-columns: 1fr auto;
      gap: 8px; align-items: center; padding: 8px 14px; border: 0; border-bottom: 1px solid var(--line);
      background: transparent; color: var(--text); text-align: left; border-radius: 0;
    }
    .album:hover, .album.active { background: var(--hover); }
    .album-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 560; }
    .album-meta { color: var(--muted); font-size: 12px; white-space: nowrap; }
    .options { display: grid; gap: 12px; background: var(--panel); }
    .options-grid { display: grid; grid-template-columns: repeat(4, minmax(110px, 1fr)); gap: 10px; align-items: end; }
    .checks { display: flex; gap: 14px; align-items: center; color: var(--muted); }
    .check { display: inline-flex; gap: 6px; align-items: center; }
    .posts { overflow: auto; padding: 0; }
    table { width: 100%; border-collapse: collapse; table-layout: fixed; }
    th, td { border-bottom: 1px solid var(--line); padding: 9px 12px; text-align: left; vertical-align: middle; }
    th { color: var(--muted); font-size: 12px; font-weight: 600; position: sticky; top: 0; background: var(--bg); }
    td { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .cover { width: 34px; height: 34px; object-fit: cover; border-radius: 5px; background: var(--line); display: block; }
    .log {
      border-top: 1px solid var(--line); background: #111; color: #e7e7df;
      padding: 10px 12px; overflow: auto; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 12px; line-height: 1.45;
    }
    .empty { padding: 24px; color: var(--muted); }
    @media (max-width: 820px) {
      main { grid-template-columns: 1fr; }
      aside { border-right: 0; border-bottom: 1px solid var(--line); }
      .album-list { height: 240px; }
      .options-grid { grid-template-columns: 1fr 1fr; }
      .content { grid-template-rows: auto 1fr 180px; }
    }
  </style>
</head>
<body>
  <header>
    <h1>ifdian audio downloader</h1>
    <div class="row">
      <div class="status" id="status">loading</div>
      <button id="shutdown" class="danger">退出</button>
    </div>
  </header>
  <main>
    <aside>
      <div class="toolbar">
        <input id="albumSearch" placeholder="筛选专辑">
        <div class="row">
          <button id="refreshAlbums" class="secondary">刷新</button>
          <button id="preview" class="secondary">预览</button>
        </div>
      </div>
      <div class="album-list" id="albums"></div>
    </aside>
    <section class="content">
      <div class="options">
        <div class="options-grid">
          <label>标题筛选<input id="titleFilter" placeholder="可留空"></label>
          <label>数量<input id="limit" type="number" min="0" value="0"></label>
          <label>命名
            <select id="naming">
              <option value="date-title">日期 - 标题</option>
              <option value="title">标题</option>
              <option value="sn-title">编号 - 标题</option>
            </select>
          </label>
          <label>输出目录<input id="outputDir" disabled></label>
        </div>
        <div class="row">
          <div class="checks">
            <label class="check"><input id="force" type="checkbox">覆盖</label>
            <label class="check"><input id="noCover" type="checkbox">不写封面</label>
            <label class="check"><input id="writeMetadata" type="checkbox">元数据</label>
          </div>
          <button id="download" class="primary">下载</button>
        </div>
      </div>
      <div class="posts" id="posts"><div class="empty">选择专辑</div></div>
      <pre class="log" id="log"></pre>
    </section>
  </main>
  <script>
    // 前端状态：专辑列表、当前选中的专辑、下载任务轮询计时器。
    const state = { albums: [], selected: null, jobTimer: null };
    const $ = (id) => document.getElementById(id);

    // 包一层 fetch：统一解析 JSON 和错误信息。
    async function api(path, options) {
      const response = await fetch(path, options);
      const data = await response.json();
      if (!response.ok || data.error) throw new Error(data.error || response.statusText);
      return data;
    }

    // 把页面上的选项整理成后端 /api/download 需要的 JSON。
    function selectedPayload() {
      const album = state.selected;
      return {
        album_id: album?.album_id || "",
        album_title: album?.title || "",
        title: $("titleFilter").value.trim(),
        limit: Number($("limit").value || 0),
        naming: $("naming").value,
        force: $("force").checked,
        no_cover: $("noCover").checked,
        write_metadata: $("writeMetadata").checked,
      };
    }

    // 页面初始化：读取 .env 状态、输出目录和专辑列表。
    async function loadState() {
      $("status").textContent = "loading";
      const data = await api("/api/state");
      $("outputDir").value = data.output_dir || "";
      state.albums = data.albums || [];
      $("status").textContent = data.ready ? "ready" : "missing .env";
      renderAlbums();
    }

    // 渲染左侧专辑列表，支持按标题筛选。
    function renderAlbums() {
      const q = $("albumSearch").value.trim().toLowerCase();
      const albums = state.albums.filter((album) => album.title.toLowerCase().includes(q));
      $("albums").innerHTML = albums.map((album) => `
        <button class="album ${state.selected?.album_id === album.album_id ? "active" : ""}" data-id="${album.album_id}">
          <span class="album-title">${escapeHtml(album.title)}</span>
          <span class="album-meta">${album.post_count} · ${album.bought ? "已购" : "未购"}</span>
        </button>
      `).join("") || `<div class="empty">没有专辑</div>`;
      document.querySelectorAll(".album").forEach((button) => {
        button.addEventListener("click", () => {
          state.selected = state.albums.find((album) => album.album_id === button.dataset.id);
          renderAlbums();
          previewPosts();
        });
      });
    }

    // 请求后端预览接口，展示当前专辑将下载的音频。
    async function previewPosts() {
      if (!state.selected) return;
      $("posts").innerHTML = `<div class="empty">loading</div>`;
      const params = new URLSearchParams({
        album_id: state.selected.album_id,
        title: $("titleFilter").value.trim(),
        limit: $("limit").value || "0",
      });
      const data = await api(`/api/posts?${params.toString()}`);
      renderPosts(data.posts || []);
    }

    // 把预览结果渲染成表格。
    function renderPosts(posts) {
      if (!posts.length) {
        $("posts").innerHTML = `<div class="empty">没有可下载音频</div>`;
        return;
      }
      $("posts").innerHTML = `
        <table>
          <thead><tr><th style="width:56px"></th><th>标题</th><th style="width:110px">时长</th><th>文件名</th></tr></thead>
          <tbody>
            ${posts.map((post) => `
              <tr>
                <td>${post.cover_url ? `<img class="cover" src="${escapeAttr(post.cover_url)}">` : ""}</td>
                <td>${escapeHtml(post.title)}</td>
                <td>${formatDuration(post.duration)}</td>
                <td>${escapeHtml(post.filename)}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>`;
    }

    // 点击下载后通知后端开后台线程，再开始轮询任务状态。
    async function startDownload() {
      if (!state.selected) return;
      $("download").disabled = true;
      await api("/api/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(selectedPayload()),
      });
      pollJob();
      state.jobTimer = setInterval(pollJob, 1000);
    }

    // 每秒读取一次下载任务状态，并刷新日志区域。
    async function pollJob() {
      const job = await api("/api/job");
      $("download").disabled = job.running;
      $("shutdown").disabled = job.running;
      $("status").textContent = job.running ? `downloading ${job.total_handled}` : (job.error ? "error" : "ready");
      $("log").textContent = (job.logs || []).join("\n");
      $("log").scrollTop = $("log").scrollHeight;
      if (!job.running && state.jobTimer) {
        clearInterval(state.jobTimer);
        state.jobTimer = null;
      }
    }

    // 秒数转成 m:ss，便于快速扫时长。
    function formatDuration(seconds) {
      if (!seconds) return "";
      const m = Math.floor(seconds / 60);
      const s = String(seconds % 60).padStart(2, "0");
      return `${m}:${s}`;
    }

    // 简单转义，避免标题里的特殊字符破坏 HTML。
    function escapeHtml(value) {
      return String(value).replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
    }

    // 当前属性里也只需要同一套 HTML 转义。
    function escapeAttr(value) {
      return escapeHtml(value);
    }

    // 让本地 Python 服务自己退出。退出后页面留下一句提示。
    async function shutdownApp() {
      if (!confirm("退出下载器？")) return;
      $("shutdown").disabled = true;
      try {
        await api("/api/shutdown", { method: "POST" });
        document.body.innerHTML = `<div class="empty">下载器已退出，可以关闭这个页面。</div>`;
      } catch (error) {
        $("shutdown").disabled = false;
        $("status").textContent = "error";
        $("log").textContent = error.message;
      }
    }

    $("albumSearch").addEventListener("input", renderAlbums);
    $("refreshAlbums").addEventListener("click", loadState);
    $("preview").addEventListener("click", previewPosts);
    $("download").addEventListener("click", startDownload);
    $("shutdown").addEventListener("click", shutdownApp);
    $("titleFilter").addEventListener("change", previewPosts);
    $("limit").addEventListener("change", previewPosts);

    loadState().catch((error) => {
      $("status").textContent = "error";
      $("log").textContent = error.message;
    });
  </script>
</body>
</html>"""


if __name__ == "__main__":
    raise SystemExit(main())
