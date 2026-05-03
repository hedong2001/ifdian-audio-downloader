from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any


POST_LIST_URL = "https://ifdian.net/api/post/get-list"
ALBUM_LIST_URL = "https://ifdian.net/api/user/get-album-list"
ALBUM_POST_URL = "https://ifdian.net/api/user/get-album-post"
DEFAULT_PER_PAGE = 10

# macOS/Windows 文件名里不能出现这些字符。下载前统一替换掉，避免保存失败。
INVALID_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


@dataclass(frozen=True)
class Album:
    """爱发电专辑信息。"""

    album_id: str
    title: str
    post_count: int
    bought: bool


@dataclass(frozen=True)
class Post:
    """下载时真正关心的帖子字段。"""

    post_id: str
    title: str
    publish_sn: int
    publish_time: int
    audio_url: str
    cover_url: str
    duration: int
    album_ids: tuple[str, ...]
    album_titles: tuple[str, ...]


def main() -> int:
    """命令行入口：读取参数和 .env，然后按普通列表或专辑列表下载。"""

    load_dotenv(Path.cwd() / ".env")
    args = parse_args()

    token = args.token or os.getenv("IFDIAN_AUTH_TOKEN")
    user_id = args.user_id or os.getenv("IFDIAN_USER_ID")
    if not token:
        print("Missing token. Set IFDIAN_AUTH_TOKEN in .env or pass --token.", file=sys.stderr)
        return 2
    if not user_id:
        print("Missing user id. Set IFDIAN_USER_ID in .env or pass --user-id.", file=sys.stderr)
        return 2

    output_dir = Path(args.output).expanduser()
    if not args.dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)

    session = IfdianClient(token)
    total_handled = 0
    total_seen = 0
    next_publish_sn = args.publish_sn
    selected_album: Album | None = None

    if args.list_albums:
        # 只列专辑，不下载。UI 也复用了同一个接口。
        albums = session.get_albums(user_id=user_id, per_page=args.per_page)
        print_albums(albums)
        return 0

    if args.album:
        # 按专辑下载时先用“专辑列表接口”找到专辑 ID，
        # 再用“专辑帖子接口”分页取这个专辑里的音频。
        albums = session.get_albums(user_id=user_id, per_page=args.per_page)
        selected_album = find_album(albums, args.album)
        if not selected_album:
            print(f"Album not found: {args.album}", file=sys.stderr)
            return 1

        for raw_posts in session.iter_album_posts(selected_album.album_id):
            posts = [parse_post(item) for item in raw_posts]
            if args.title:
                posts = [post for post in posts if args.title in post.title]
            total_seen += len(posts)
            total_handled = handle_posts(
                posts=posts,
                args=args,
                output_dir=output_dir / sanitize_filename(selected_album.title),
                token=token,
                cover_cache={},
                total_handled=total_handled,
            )
            if args.limit and total_handled >= args.limit:
                print(f"done: reached --limit {args.limit}")
                return 0
            if args.no_paginate:
                break

        print(f"finished: album {selected_album.title}, seen {total_seen}, handled {total_handled}")
        return 0

    while True:
        # 不指定专辑时，走普通帖子列表接口，按 publish_sn 往前翻页。
        payload = session.get_posts(
            user_id=user_id,
            publish_sn=next_publish_sn,
            per_page=args.per_page,
            plan_id=args.plan_id,
            album_id="",
            title=args.title,
        )
        raw_posts = payload.get("data", {}).get("list") or []
        if not raw_posts:
            break
        has_more = bool(payload.get("data", {}).get("has_more"))

        posts = [parse_post(item) for item in raw_posts]
        total_seen += len(posts)
        total_handled = handle_posts(
            posts=posts,
            args=args,
            output_dir=output_dir,
            token=token,
            cover_cache={},
            total_handled=total_handled,
        )
        if args.limit and total_handled >= args.limit:
            print(f"done: reached --limit {args.limit}")
            return 0

        if args.no_paginate or not has_more:
            break
        next_publish_sn = min(int(item.get("publish_sn") or 0) for item in raw_posts)
        if next_publish_sn <= 0:
            break

    print(f"finished: seen {total_seen}, handled {total_handled}")
    return 0


def parse_args() -> argparse.Namespace:
    """定义命令行参数。"""

    parser = argparse.ArgumentParser(description="Download unlocked audio posts from ifdian.net.")
    parser.add_argument("--token", help="Auth token. Defaults to IFDIAN_AUTH_TOKEN.")
    parser.add_argument("--user-id", help="Creator user id. Defaults to IFDIAN_USER_ID.")
    parser.add_argument("--output", default="downloads", help="Output directory.")
    parser.add_argument("--publish-sn", type=int, default=0, help="Start before this publish_sn. 0 means latest.")
    parser.add_argument("--per-page", type=int, default=DEFAULT_PER_PAGE, help="Posts per API page.")
    parser.add_argument("--limit", type=int, default=0, help="Maximum number of audio files to handle.")
    parser.add_argument("--plan-id", default="", help="Optional plan_id filter.")
    parser.add_argument("--album", default="", help="Download only posts in an album. Accepts album title or album_id.")
    parser.add_argument("--album-id", default="", help=argparse.SUPPRESS)
    parser.add_argument("--list-albums", action="store_true", help="List albums found in posts, then exit.")
    parser.add_argument("--title", default="", help="Optional title search keyword.")
    parser.add_argument(
        "--naming",
        choices=["date-title", "title", "sn-title"],
        default="date-title",
        help="Filename style. Defaults to readable date-title names.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print files without downloading.")
    parser.add_argument("--force", action="store_true", help="Redownload existing files.")
    parser.add_argument("--no-cover", action="store_true", help="Do not embed cover art into MP3 files.")
    parser.add_argument("--write-metadata", action="store_true", help="Save post metadata under .metadata/.")
    parser.add_argument("--no-paginate", action="store_true", help="Only request one API page.")
    parser.add_argument("--sleep", type=float, default=0.2, help="Seconds to wait between downloads.")
    parser.add_argument("--timeout", type=int, default=60, help="HTTP timeout in seconds.")
    args = parser.parse_args()
    if args.album_id and not args.album:
        args.album = args.album_id
    return args


class IfdianClient:
    """爱发电 API 的小封装：负责加登录 cookie、发请求、检查返回码。"""

    def __init__(self, token: str):
        self.token = token

    def get_albums(self, *, user_id: str, per_page: int) -> list[Album]:
        """获取创作者的全部专辑列表。"""

        albums: list[Album] = []
        page = 1
        while True:
            payload = self.get_json(
                ALBUM_LIST_URL,
                {
                    "user_id": user_id,
                    "page": str(page),
                    "per_page": str(per_page),
                },
            )
            raw_albums = payload.get("data", {}).get("list") or []
            if not raw_albums:
                break
            albums.extend(parse_album(item) for item in raw_albums)
            if len(raw_albums) < per_page:
                break
            page += 1
        return albums

    def iter_album_posts(self, album_id: str):
        """逐页产出某个专辑里的帖子。

        这个接口的分页方式比较特别：
        第一页 lastRank 传空字符串，后续把上一页最后一条的 rank 传回去。
        """

        last_rank = ""
        while True:
            payload = self.get_json(
                ALBUM_POST_URL,
                {
                    "album_id": album_id,
                    "lastRank": last_rank,
                    "rankOrder": "desc",
                    "rankField": "publish_sn",
                },
            )
            raw_posts = payload.get("data", {}).get("list") or []
            if not raw_posts:
                break
            yield raw_posts
            if not payload.get("data", {}).get("has_more"):
                break
            last_rank = str(raw_posts[-1].get("rank") or raw_posts[-1].get("publish_sn") or "")
            if not last_rank:
                break

    def get_posts(
        self,
        *,
        user_id: str,
        publish_sn: int,
        per_page: int,
        plan_id: str,
        album_id: str,
        title: str,
    ) -> dict[str, Any]:
        """获取普通帖子列表，不按专辑过滤。"""

        query = {
            "user_id": user_id,
            "type": "old",
            "publish_sn": str(publish_sn or ""),
            "per_page": str(per_page),
            "group_id": album_id,
            "all": "1",
            "is_public": "",
            "plan_id": plan_id,
            "title": title,
            "name": "",
        }
        return self.get_json(POST_LIST_URL, query)

    def get_json(self, base_url: str, query: dict[str, str]) -> dict[str, Any]:
        """发起 GET 请求并解析 JSON。"""

        url = f"{base_url}?{urllib.parse.urlencode(query)}"
        request = urllib.request.Request(
            url,
            headers={
                "Cookie": f"auth_token={self.token}",
                "User-Agent": "Mozilla/5.0 ifdian-audio-downloader/0.1",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if payload.get("ec") != 200:
            raise RuntimeError(f"API error {payload.get('ec')}: {payload.get('em')}")
        return payload


def parse_album(item: dict[str, Any]) -> Album:
    """把接口返回的一条专辑 JSON 转成 Album。"""

    return Album(
        album_id=str(item.get("album_id") or ""),
        title=str(item.get("title") or "untitled"),
        post_count=int(item.get("post_count") or 0),
        bought=bool(item.get("bought")),
    )


def parse_post(item: dict[str, Any]) -> Post:
    """把接口返回的一条帖子 JSON 转成 Post。"""

    ext = item.get("ext") or {}
    albums = item.get("albums") or []
    return Post(
        post_id=str(item.get("post_id") or ""),
        title=str(item.get("title") or "untitled"),
        publish_sn=int(item.get("publish_sn") or 0),
        publish_time=int(item.get("publish_time") or 0),
        audio_url=str(item.get("audio") or ""),
        cover_url=find_cover_url(item),
        duration=int(ext.get("audio_duration") or 0),
        album_ids=tuple(str(album_id) for album_id in (item.get("album_ids") or []) if album_id),
        album_titles=tuple(str(album.get("title") or "") for album in albums if album.get("title")),
    )


def find_cover_url(item: dict[str, Any]) -> str:
    """从帖子和专辑字段里找一个可用封面图。"""

    for value in (item.get("audio_thumb"), item.get("cover")):
        if value:
            return str(value)
    for album in item.get("albums") or []:
        if album.get("cover"):
            return str(album["cover"])
    return ""


def build_filename(post: Post, naming: str) -> str:
    """根据命名方式生成最终 MP3 文件名。"""

    title = sanitize_filename(post.title)
    if naming == "title":
        return f"{title}.mp3"
    if naming == "date-title" and post.publish_time:
        prefix = time.strftime("%Y-%m-%d", time.localtime(post.publish_time))
    else:
        prefix = str(post.publish_sn or post.post_id or "unknown")
    return f"{prefix} - {title}.mp3"


def sanitize_filename(value: str, max_length: int = 140) -> str:
    """清理文件名，避免非法字符和过长标题。"""

    cleaned = INVALID_FILENAME_CHARS.sub("_", value)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned or "untitled")[:max_length]


def normalize_album_text(value: str) -> str:
    """专辑名匹配时忽略空格和大小写。"""

    return re.sub(r"\s+", "", value).casefold()


def find_album(albums: list[Album], album_filter: str) -> Album | None:
    """支持用完整专辑名、部分专辑名或 album_id 找专辑。"""

    needle = normalize_album_text(album_filter)
    for album in albums:
        if needle == normalize_album_text(album.album_id) or needle == normalize_album_text(album.title):
            return album
    for album in albums:
        if needle in normalize_album_text(album.title):
            return album
    return None


def print_albums(albums: list[Album]) -> None:
    """命令行模式下打印专辑列表。"""

    if not albums:
        print("No albums found in scanned posts.")
        return
    for album in sorted(albums, key=lambda item: item.title):
        bought = "bought" if album.bought else "not bought"
        print(f"{album.title} | album_id={album.album_id} | posts={album.post_count} | {bought}")


def handle_posts(
    *,
    posts: list[Post],
    args: argparse.Namespace,
    output_dir: Path,
    token: str,
    cover_cache: dict[str, tuple[bytes, str] | None],
    total_handled: int,
) -> int:
    """下载一批帖子。

    这里同时处理跳过已有文件、写元数据、写封面、下载间隔等通用逻辑。
    CLI 和 UI 的下载逻辑保持一致，避免两套代码行为不一样。
    """

    for post in posts:
        if not post.audio_url:
            print(f"skip locked/no-audio: {post.title}")
            continue
        if args.limit and total_handled >= args.limit:
            return total_handled

        filename = build_filename(post, args.naming)
        target = output_dir / filename

        if args.dry_run:
            print(f"would download: {target}")
            total_handled += 1
            continue

        output_dir.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.stat().st_size > 0 and not args.force:
            print(f"skip existing: {target}")
        else:
            print(f"download: {target}")
            download_file(post.audio_url, target, token, args.timeout)
            if args.write_metadata:
                write_metadata(metadata_target(output_dir, target), post)
        if not args.no_cover:
            embed_cover_art(target, post, token, args.timeout, cover_cache)
        total_handled += 1

        if args.sleep > 0:
            time.sleep(args.sleep)
    return total_handled


def metadata_target(output_dir: Path, audio_target: Path) -> Path:
    """元数据文件统一放到隐藏的 .metadata 目录，避免 Finder 里一堆 JSON。"""

    return output_dir / ".metadata" / f"{audio_target.name}.json"


def download_file(url: str, target: Path, token: str, timeout: int) -> None:
    """下载音频文件。

    先写到 .part 临时文件，完整下载后再替换成正式文件名，
    这样中途失败不会留下一个看起来正常但其实不完整的 MP3。
    """

    tmp_target = target.with_suffix(target.suffix + ".part")
    request = urllib.request.Request(
        url,
        headers={
            "Cookie": f"auth_token={token}",
            "User-Agent": "Mozilla/5.0 ifdian-audio-downloader/0.1",
            "Referer": "https://ifdian.net/",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response, tmp_target.open("wb") as output:
            while True:
                chunk = response.read(1024 * 256)
                if not chunk:
                    break
                output.write(chunk)
        tmp_target.replace(target)
    except urllib.error.HTTPError as exc:
        if tmp_target.exists():
            tmp_target.unlink()
        raise RuntimeError(f"download failed with HTTP {exc.code}: {target.name}") from exc


def embed_cover_art(
    target: Path,
    post: Post,
    token: str,
    timeout: int,
    cover_cache: dict[str, tuple[bytes, str] | None],
) -> None:
    """下载封面并写入 MP3。

    封面失败不应该影响音频本身，所以这里捕获异常后只打印警告。
    """

    if not post.cover_url:
        return
    try:
        cover = get_cover(post.cover_url, token, timeout, cover_cache)
        if not cover:
            return
        cover_data, mime_type = cover
        write_mp3_cover(target, post, cover_data, mime_type)
    except Exception as exc:
        print(f"warn: could not embed cover for {target.name}: {exc}", file=sys.stderr)


def get_cover(
    url: str,
    token: str,
    timeout: int,
    cover_cache: dict[str, tuple[bytes, str] | None],
) -> tuple[bytes, str] | None:
    """下载封面图，并用缓存避免同一张封面重复请求。"""

    if url in cover_cache:
        return cover_cache[url]

    request = urllib.request.Request(
        url,
        headers={
            "Cookie": f"auth_token={token}",
            "User-Agent": "Mozilla/5.0 ifdian-audio-downloader/0.1",
            "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
            "Referer": "https://ifdian.net/",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            cover_data = response.read()
            mime_type = response.headers.get_content_type()
    except urllib.error.HTTPError:
        cover_cache[url] = None
        return None

    if not mime_type.startswith("image/") or not cover_data:
        cover_cache[url] = None
        return None
    cover_cache[url] = (cover_data, mime_type)
    return cover_cache[url]


def write_mp3_cover(target: Path, post: Post, cover_data: bytes, mime_type: str) -> None:
    """用 mutagen 写 MP3 的 ID3 标签，包括封面、标题、专辑和日期。"""

    try:
        from mutagen.id3 import APIC, TALB, TDRC, TIT2, ID3, ID3NoHeaderError
    except ModuleNotFoundError as exc:
        raise RuntimeError("mutagen is not installed. Run: python3 -m pip install mutagen") from exc

    try:
        tags = ID3(target)
    except ID3NoHeaderError:
        tags = ID3()

    tags.delall("APIC")
    tags.delall("TIT2")
    tags.delall("TALB")
    tags.delall("TDRC")
    tags.add(APIC(encoding=3, mime=mime_type, type=3, desc="Cover", data=cover_data))
    tags.add(TIT2(encoding=3, text=post.title))
    if post.album_titles:
        tags.add(TALB(encoding=3, text=post.album_titles[0]))
    if post.publish_time:
        tags.add(TDRC(encoding=3, text=time.strftime("%Y-%m-%d", time.localtime(post.publish_time))))
    tags.save(target, v2_version=3)


def write_metadata(target: Path, post: Post) -> None:
    """把帖子关键信息保存成 JSON，方便以后排查来源。"""

    data = {
        "post_id": post.post_id,
        "title": post.title,
        "publish_sn": post.publish_sn,
        "publish_time": post.publish_time,
        "cover_url": post.cover_url,
        "duration": post.duration,
        "album_ids": list(post.album_ids),
        "album_titles": list(post.album_titles),
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_dotenv(path: Path) -> None:
    """读取项目根目录 .env，把里面的 KEY=VALUE 放到环境变量里。"""

    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


if __name__ == "__main__":
    raise SystemExit(main())
