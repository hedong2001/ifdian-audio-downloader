# ifdian-audio-downloader

Download audio files from unlocked posts on ifdian.net.

## Quick start

Create or refresh the project virtual environment:

```bash
cd /Users/hedong/工具/ifdian-audio-downloader
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

Run the downloader from that virtual environment:

```bash
cd /Users/hedong/工具/ifdian-audio-downloader
.venv/bin/python -m ifdian_downloader.cli --dry-run --limit 5
.venv/bin/python -m ifdian_downloader.cli --limit 5
```

Run the local UI:

```bash
./start-ui.sh
```

After installation, this also works:

```bash
.venv/bin/ifdian-audio-ui --open
```

The downloader reads local settings from `.env`:

```bash
IFDIAN_AUTH_TOKEN=your_auth_token
IFDIAN_USER_ID=creator_user_id
```

Downloaded audio files are saved to `downloads/` with readable names like `2026-02-28 - Episode title.mp3`. Cover art is embedded into MP3 files by default.

## Common commands

Open the UI without opening a browser automatically:

```bash
.venv/bin/python -m ifdian_downloader.ui
```

List the next 10 downloadable audio posts without writing files:

```bash
.venv/bin/python -m ifdian_downloader.cli --dry-run --limit 10
```

List albums:

```bash
.venv/bin/python -m ifdian_downloader.cli --list-albums
```

Download one album by name:

```bash
.venv/bin/python -m ifdian_downloader.cli --album 长青集
```

Album downloads are saved under `downloads/专辑名/`.

Download without embedding cover art:

```bash
.venv/bin/python -m ifdian_downloader.cli --album 长青集 --no-cover
```

Download one API page only:

```bash
.venv/bin/python -m ifdian_downloader.cli --no-paginate
```

Start from a known `publish_sn`:

```bash
.venv/bin/python -m ifdian_downloader.cli --publish-sn 17722973543308
```

Use title-only filenames:

```bash
.venv/bin/python -m ifdian_downloader.cli --naming title
```

Use original `publish_sn`-based filenames:

```bash
.venv/bin/python -m ifdian_downloader.cli --naming sn-title
```

Search by title:

```bash
.venv/bin/python -m ifdian_downloader.cli --title 电影
```

Save post metadata too:

```bash
.venv/bin/python -m ifdian_downloader.cli --album 长青集 --write-metadata
```

Metadata files are saved under `.metadata/` inside the output folder.

## Notes

- The token is sent as the `auth_token` cookie, which is required for the API to return unlocked audio URLs.
- Use `.venv/bin/python` so dependencies stay inside this project.
- Existing files are skipped by default. Use `--force` to download again.
- Locked posts or posts without audio are skipped.
- Keep `.env` private. It is ignored by git.
