# ifdian-audio-downloader

这是一个爱发电音频下载小工具。它可以读取你已经解锁的帖子音频，按专辑下载到本地，并自动把封面写进 MP3 文件。

主要功能：

- 查看爱发电专辑列表
- 按专辑下载音频
- 下载前预览会保存哪些文件
- 自动跳过已经存在的 MP3
- 默认文件名为 `日期 - 标题.mp3`
- 默认把封面写进 MP3，Finder 和音乐 App 更容易显示封面
- 可选保存帖子元数据 JSON，放在隐藏的 `.metadata/` 目录

## 文件说明

```text
ifdian_downloader/cli.py   命令行下载器，真正的下载逻辑在这里
ifdian_downloader/ui.py    本地网页 UI，复用 cli.py 里的下载逻辑
scripts/start-ui.sh        一键启动 UI 的脚本
启动下载器.command          Finder 双击入口，内部调用 scripts/start-ui.sh
pyproject.toml             项目依赖和命令入口
.env.example               配置示例
.env                       你的真实登录配置，不会提交到 git
downloads/                 下载目录，不会提交到 git
.venv/                     Python 虚拟环境，不会提交到 git
.git/                      git 仓库数据，不用手动改
```

## 首次准备

进入项目目录：

```bash
cd /Users/hedong/工具/ifdian-audio-downloader
```

创建或刷新虚拟环境：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

复制配置文件：

```bash
cp .env.example .env
```

然后编辑 `.env`：

```bash
IFDIAN_AUTH_TOKEN=你的爱发电 auth_token
IFDIAN_USER_ID=创作者 user_id
```

说明：

- `IFDIAN_AUTH_TOKEN` 是登录爱发电后浏览器里的 `auth_token` cookie。
- `IFDIAN_USER_ID` 是创作者 ID。
- `.env` 里有私密登录信息，已经被 `.gitignore` 忽略，不会进 git。

## 启动 UI

最简单的方式：

```bash
./scripts/start-ui.sh
```

在 Finder 里也可以直接双击：

```text
启动下载器.command
```

启动脚本会自动：

- 进入项目目录
- 如果没有 `.venv` 就创建
- 安装或刷新项目依赖
- 启动本地 UI
- 自动打开浏览器页面

默认地址是：

```text
http://127.0.0.1:8765
```

如果 UI 已经在运行，再执行启动脚本会直接打开已有页面，不会重复启动。

## UI 怎么用

1. 左侧选择专辑。
2. 右侧会预览这个专辑里的音频。
3. 可以设置数量、标题筛选、文件命名方式。
4. 点击“下载”。
5. 下方日志会显示下载进度。
6. 不用时点击右上角“退出”，本地服务会自动关闭。

下载结果会保存到：

```text
downloads/专辑名/
```

例如：

```text
downloads/毒草集/2026-04-01 - 毒草集004：《自由之声》（约6.7分，杨超_黄非_波米）.mp3
```

## 常用命令行

虽然推荐用 UI，但命令行也可以用。

列出专辑：

```bash
.venv/bin/python -m ifdian_downloader.cli --list-albums
```

预览最新 10 个可下载音频，不写文件：

```bash
.venv/bin/python -m ifdian_downloader.cli --dry-run --limit 10
```

按专辑下载：

```bash
.venv/bin/python -m ifdian_downloader.cli --album 长青集
```

只下载前 5 个：

```bash
.venv/bin/python -m ifdian_downloader.cli --album 长青集 --limit 5
```

按标题筛选：

```bash
.venv/bin/python -m ifdian_downloader.cli --album 长青集 --title 电影
```

重新下载已经存在的文件：

```bash
.venv/bin/python -m ifdian_downloader.cli --album 长青集 --force
```

不写入封面：

```bash
.venv/bin/python -m ifdian_downloader.cli --album 长青集 --no-cover
```

保存帖子元数据：

```bash
.venv/bin/python -m ifdian_downloader.cli --album 长青集 --write-metadata
```

元数据会保存到：

```text
downloads/专辑名/.metadata/
```

## 文件命名

默认命名：

```text
日期 - 标题.mp3
```

例如：

```text
2026-04-01 - 毒草集004：《自由之声》（约6.7分，杨超_黄非_波米）.mp3
```

只用标题：

```bash
.venv/bin/python -m ifdian_downloader.cli --album 长青集 --naming title
```

使用爱发电原始编号：

```bash
.venv/bin/python -m ifdian_downloader.cli --album 长青集 --naming sn-title
```

## 代码大概怎么分工

`cli.py` 负责核心逻辑：

- 读取 `.env`
- 请求爱发电接口
- 解析专辑和帖子
- 下载 MP3
- 写入封面
- 跳过已有文件

`ui.py` 负责本地网页：

- 启动 `http://127.0.0.1:8765`
- 把专辑列表返回给浏览器
- 预览帖子列表
- 点击下载后开后台线程
- 每秒给页面返回下载日志

UI 没有重新写一套下载逻辑，而是调用 `cli.py` 里的函数。这样命令行和 UI 的行为会保持一致。

## 注意事项

- 只能下载你账号已经有权限访问的音频。
- `.env` 里是登录凭证，不要发给别人。
- `downloads/`、`.venv/`、`.env` 都已经被 git 忽略。
- 如果 MP3 已经存在，默认会跳过；需要重新下载时加 `--force` 或在 UI 里勾选“覆盖”。
- 如果 Finder 没有立刻显示封面，可能是 macOS 缓存，稍等或重新打开文件夹即可。
