# Novel Translator

Local web app for translating Chinese or Korean web novels into English. It supports single-chapter and bulk translation, keeps terminology consistent with a novel-specific glossary, and exports completed chapters as EPUB.

## Features

- Translate one chapter or a selected chapter range.
- Extract and maintain names, places, ranks, techniques, artifacts, and other recurring terms.
- Use OpenRouter or a ChatGPT-authenticated Codex backend independently for glossary extraction and translation.
- Reject incomplete translations that still contain Chinese or Korean text and attempt an automatic repair.
- Export translated chapters, navigation, and cover art as EPUB.
- Track token usage, OpenRouter-reported cost, and available Codex quota.

## Quick Start

Requirements:

- Python 3.11 or newer
- Node.js 22 or newer
- An OpenRouter API key, an eligible ChatGPT/Codex account, or both

Start the app from PowerShell:

```powershell
.\run_app.ps1
```

Then open [http://127.0.0.1:8765](http://127.0.0.1:8765). The script installs frontend packages when needed and builds the frontend before starting the server.

Optional flags:

```powershell
.\run_app.ps1 -Port 8770
.\run_app.ps1 -SkipBuild
```

Open Settings to save an OpenRouter API key or sign in with ChatGPT for Codex access. Local configuration is stored in the ignored `data/translator_config.json`; ChatGPT credentials remain in Codex's credential store.

## Docker

Build and start the app:

```powershell
docker compose up --build
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765). The local `data/` directory is mounted into the container, so books, translations, glossaries, and configuration persist between runs.

## Translation

Place source `.txt` chapters under:

```text
data/<novel name>/source/
```

Each chapter should have its title on the first line and the body below it.

Two translation modes are available:

- **Translate + Glossary** extracts or updates terminology first, then translates with the updated glossary.
- **Translate Only** skips glossary extraction and translates with the current glossary.

Translated chapters are saved under `data/<novel name>/translated/` using the original filename. Bulk progress is saved automatically and can resume after an interruption.

## Glossary Context

Each novel has its own glossary at:

```text
data/<novel name>/glossary/glossary.json
```

Glossary entries contain a source term, its established English rendering, a category, and optional gender or pronoun information.

Settings provides two glossary context strategies:

- **Full glossary** sends every established entry to glossary extraction.
- **Recent 100 chapters** freezes terms found in the previous 100 chapters during bulk translation, rebuilds the snapshot every 50 translated chapters, and appends newly created or returning exact-match terms. Banked updates to existing entries are saved at each refresh. This limits context growth while preserving a stable prompt prefix between refreshes.

Single-chapter translation in recent mode uses the previous 100 chapters plus exact glossary matches from the selected chapter.

## EPUB Export

After translating at least one chapter, use **Export EPUB** from the novel sidebar. The EPUB includes all available translated chapters, a linked table of contents, navigation metadata, and the downloaded cover when present.

## OPDS Feed (KOReader)

The app serves an OPDS catalog at `/opds` so e-readers can download the EPUB exports directly. Every reader-facing URL is under `/opds`, so a reverse proxy can expose just that path.

- Each download link includes a version (`?v=<chapters>-<hash>`) that changes when chapters are added or re-translated, the title changes, or the cover changes. KOReader's catalog sync only notices new links, so this is what lets it pick up updates.
- Books are listed most recently updated first, as KOReader's sync expects.
- No author is included, so KOReader saves each book as `<Title>.epub`. Because the filename stays the same, overwriting the file keeps your reading position.

To require a password, set environment variables before starting the app:

```powershell
$env:NOVEL_TRANSLATOR_OPDS_PASSWORD = "long-random-password"
$env:NOVEL_TRANSLATOR_OPDS_USERNAME = "kindle"   # optional, defaults to "kindle"
```

Leaving the password unset disables authentication, which suits access from your home network only. In KOReader, add `http://<pc-ip>:8765/opds` (or your public `/opds` URL) as an OPDS catalog, turn on **Sync catalog**, set a sync folder, and use **Force sync** to replace books with their latest version.

## Downloaders

The app supports downloads from UU看書, 69书吧, 52shuku, novel543, Bookto, TWKAN, and Qidian. Bookto
domain changes are handled automatically. The downloaders can also be run as
modules from the repository root:

```powershell
python -m scraper.download_52shuku https://www.52shuku.net/jiakong/28_b/bjX32.html 1 30
python -m scraper.download_uukanshu https://uukanshu.cc/book/25771/ 1 30
python -m scraper.download_69shuba https://www.69shuba.com/book/77582.htm 1 30
python -m scraper.download_novel543 https://www.novel543.com/0517654496/ 1 30
python -m scraper.download_bookto "https://bookto24.com/bbs/board.php?bo_table=novel&wr_id=27341&spage=1" 1 30
```

Run the same commands through Docker when using the containerized app so files are written to the mounted `data/` directory:

```powershell
docker compose run --rm novel-translator python -m scraper.download_uukanshu https://uukanshu.cc/book/25771/ 1 30
```

Downloaders save chapters and available cover art under the novel's `source/` directory.

### Browser

The **Browser** page in the sidebar shows a Chromium running on the server. Click, type,
scroll and paste into it to browse or log in to sites. Its profile is kept in
`data/browser-profile/`, so sign-ins persist between sessions, and logging in to Qidian
there saves the session for Qidian downloads automatically. Chromium closes after 10 idle
minutes and reopens on the next visit.

### Switching sources mid-book

A book's **Sources** tab shows its current link and lets you change it at any point, for
example when a site stops updating. Enter the new book page URL, the book chapter to
continue at, and that chapter's number on the new site. The difference is stored as the
book's chapter offset, so later downloads from the new site are numbered to continue the
same book. Every source the book has used is kept in `metadata.json` as its history.

## Data Layout

```text
data/<novel>/source/       Source chapters and cover
data/<novel>/translated/   English chapters and EPUB exports
data/<novel>/glossary/     Novel-specific glossary
data/bulk/                 Saved bulk translation progress
data/logs/                 Activity and LLM failure logs
data/translator_config.json Local settings and API key
```

`data/logs/activity.jsonl` has one line per translation event: bulk runs starting and
stopping, each chapter's glossary step and translation finishing (with time and tokens),
retries with their reason, and failures. The server console prints the same lines.
`data/logs/llm_failures.jsonl` keeps the details of failed requests and unusable
responses, tagged with the novel, chapter, request kind, attempt and model. Both rotate
by size (activity at 5 MB, failures at 10 MB) and keep three older files, such as
`activity.1.jsonl`.

Deleting a book from its page removes its source chapters, translations, glossary, and saved bulk state.

## Development

For frontend hot reload, start the backend on port `8765`, then run:

```powershell
cd frontend
npm run dev
```

Open [http://127.0.0.1:5173](http://127.0.0.1:5173).

Run backend tests and verify the frontend build with the commands below. Tests
write only to a temporary folder, never to `data/`; each test module starts with
`import tests` to make sure of that.

```powershell
python -m unittest discover -s tests -p "test_*.py"
cd frontend
npm run build
```
