# BookPacer

A small web tool that keeps you on pace with your library books so you finish
them before they are due. Enter your current place in each book and BookPacer
tells you how many pages to read each night — with an optional daily Discord
webhook reminder.

## Features

- 📖 Track any number of library books: title, author, total pages, current
  page, and due date.
- ⏸️ Pause unfinished books into a **To Be Continued** list with saved progress,
  then resume later with a new due date or drop them.
- 🎯 Automatic pacing: pages per night (rounded up) to finish exactly on the
  due date, with overdue and finished states.
- 🔔 **Discord reminders**: one webhook message per day with tonight's page
  goal for every book. Books with no due date still show current progress.
- 🔄 **Hardcover sync**: Currently Reading and Paused books, including page
  progress, are pulled from Hardcover before the reminder. Due dates stay in
  BookPacer.
- 💾 Everything is stored locally in a single JSON file — no database needed.

## Setup

Requires Python 3.10+.

```bash
pip install -r requirements.txt
python -m bookpacer.app
```

Then open <http://127.0.0.1:5000>.

## Using BookPacer

1. **Add a book** with its title, total page count, your current page, and the
   library due date.
2. **Update your current page** in that book's row each day as you read —
   type the new page number and click *Update*.
3. **Pause a book** when you need to stop early — it moves to *To Be Continued*
   with title, author, pages read, and total pages saved.
4. **Resume later** by setting a new due date, or drop it from *To Be Continued*
   if you're done with it.
5. **Paste your Discord webhook URL** in the settings section
   (Discord channel → *Edit Channel → Integrations → Webhooks → New Webhook*).
   Use *Send reminder now* to test it.

## Accessing BookPacer from your phone

Running `python -m bookpacer.app` only serves BookPacer on your own computer
(`127.0.0.1`), which isn't reachable from your phone unless it's hosted
somewhere else. If you're fine with it being reachable on the public
internet, host it on a small always-on service with persistent storage —
**[PythonAnywhere](https://www.pythonanywhere.com)** works well for this:
its free tier runs Flask apps directly (no code changes needed), keeps your
`data/bookpacer.json` on real persistent disk, and even includes one free
daily scheduled task, which is enough to run `python -m bookpacer.remind`.

> Netlify won't work for BookPacer as-is — it's built for static sites and
> stateless serverless functions, so `data/bookpacer.json` would be wiped on
> every deploy/cold start. Using it would mean replacing the JSON file with an
> external database, which is a rewrite rather than a hosting change.

Since the app will be reachable by anyone who finds the URL, set a shared
password so only you can add/update/delete books or change settings — see
**Protecting a public deployment** below.

### Updating from your phone without opening the browser

Instead of the web page, you can update a book's progress with a single curl
command — handy for an iOS Shortcut you run once a day:

```bash
curl -u bookpacer:yourpassword -X POST https://your-app-url/api/progress \
  --data-urlencode "title=The Midnight Library" \
  --data-urlencode "current_page=150"
```

It looks the book up by title (case-insensitive) and returns a short plain-text
reply, e.g. `The Midnight Library: 150/304 pages. Read 8 pages/night to stay
on pace.` — good for an iOS Shortcut's *Get Contents of URL* action (`POST`,
request body = form fields `title` / `current_page`, header
`Authorization: Basic <base64 of bookpacer:yourpassword>`) followed by
*Show Result*.

## Protecting a public deployment

Set `BOOKPACER_PASSWORD` to require HTTP Basic Auth on every request (any
username, that password). It's opt-in — leave it unset for local use and
the app stays open, exactly as before:

```bash
BOOKPACER_PASSWORD=yourpassword python -m bookpacer.app
```

## Daily Discord reminders

There are two ways to trigger it, depending on where BookPacer runs.

### Running locally or on a host you can schedule directly

```bash
python -m bookpacer.remind
```

`python -m bookpacer.remind` syncs from Hardcover first when
`HARDCOVER_API_TOKEN` is set, then sends the webhook. If Hardcover is
unreachable or the token is missing, it logs the skip and sends the reminder
from the JSON file already on disk. Nothing is wiped.

The webhook URL comes from the saved settings, or from the
`DISCORD_WEBHOOK_URL` environment variable (handy for CI-based scheduling).

#### Example: cron (Linux/macOS)

```cron
0 18 * * *  cd /path/to/BookPacer && /usr/bin/python3 -m bookpacer.remind
```

### Hosted remotely without a scheduler (e.g. PythonAnywhere's free tier)

PythonAnywhere's free tier only gives you one *free* scheduled task, and
paid plans are needed for more — but you don't need one at all. The app
already exposes `POST /remind`, which syncs from Hardcover when the server
has `HARDCOVER_API_TOKEN` and then sends tonight's reminder from the data
on that server. Have GitHub Actions call
that endpoint on a schedule instead of running `bookpacer.remind` itself,
so there's no need to duplicate or sync your books data into a secret:

```yaml
# .github/workflows/daily-reminder.yml
name: Daily reading reminder
on:
  schedule:
    - cron: "30 2 * * *"   # UTC — pick your evening
  workflow_dispatch:

jobs:
  remind:
    runs-on: ubuntu-latest
    env:
      BOOKPACER_URL: ${{ secrets.BOOKPACER_URL }}
      BOOKPACER_PASSWORD: ${{ secrets.BOOKPACER_PASSWORD }}
    steps:
      - name: Skip when reminder secrets are not configured
        if: ${{ env.BOOKPACER_URL == '' || env.BOOKPACER_PASSWORD == '' }}
        run: |
          echo "Skipping reminder: set both BOOKPACER_URL and BOOKPACER_PASSWORD repository secrets to enable this workflow."
      - name: Trigger remote reminder
        if: ${{ env.BOOKPACER_URL != '' && env.BOOKPACER_PASSWORD != '' }}
        run: |
          curl -fsS -u "bookpacer:$BOOKPACER_PASSWORD" -X POST "${BOOKPACER_URL%/}/remind"
```

Add two repository secrets (**Settings → Secrets and variables →
Actions**):

- `BOOKPACER_URL` — e.g. `https://yourusername.pythonanywhere.com`
- `BOOKPACER_PASSWORD` — the same value as your app's `BOOKPACER_PASSWORD`

This only works if the deployment has `BOOKPACER_PASSWORD` set (see
**Protecting a public deployment** above) — without it, anyone could hit
`/remind` and spam your Discord webhook.

If those two secrets are not configured yet, the workflow now exits cleanly
with a skip message instead of failing with an invalid `curl` URL.


## Configuration

| Environment variable    | Purpose                                                        |
| ----------------------- | -------------------------------------------------------------- |
| `BOOKPACER_DATA`        | Path to the JSON data file (default `data/bookpacer.json`)     |
| `BOOKPACER_PASSWORD`    | If set, requires HTTP Basic Auth (any username) on every request |
| `DISCORD_WEBHOOK_URL`   | Webhook URL override for `python -m bookpacer.remind`          |
| `HARDCOVER_API_TOKEN`   | Read-only Hardcover token. If unset, sync is skipped           |

## Hardcover sync

Reading status and page progress come from the signed-in Hardcover account.
BookPacer posts a read-only GraphQL query to `https://api.hardcover.app/v1/graphql`
with `authorization: Bearer <token>`.

- **Currently Reading** (`user_books.status_id` 2) becomes the active list.
- **Paused** (`status_id` 4) becomes **To Be Continued**.
- Current page is `user_book_reads.progress_pages` on the unfinished read.
- Page totals use that read's `edition.pages` when it is set, then the library
  entry's edition, then `books.pages`, so the count matches the edition being read.
- Books are matched on Hardcover `user_books.id`, then `books.id`. A book that
  was typed in by hand is linked once by title, then remembered by those ids.
- A book with no due date still syncs. The reminder shows pages left and does
  not call it overdue.
- If the token is missing, or Hardcover returns an error, the JSON file is not
  written.

Create a Hardcover API key from the account settings page (see the
[getting started guide](https://docs.hardcover.app/api/getting-started/)).
The sync reads `me`, `user_books`, and nested book, edition, and author
fields, so the key needs **`read:me`**, **`read:library`**, and
**`read:catalog`**. It does not write to Hardcover.

```bash
python -m bookpacer.hardcover_sync
```

`python -m bookpacer.remind` runs that sync and then sends Discord.
`POST /remind` does the same thing when the web process has the token.

### Due dates

Hardcover has no library due date. BookPacer keeps whatever due date is
already on the book, including across later syncs. Set one from outside with
the CLI or with `POST /api/due` (covered by `BOOKPACER_PASSWORD` when that is
set). Ids are the stable handle; a title works for a book already in the file.
An id that is not in the file yet is stored and applied on the next sync.
Pass an empty due date, or `--clear`, to remove it. The book stays.

```bash
python -m bookpacer.due --user-book-id 12345 --due-date 2026-12-15
python -m bookpacer.due --book-id 67890 --due-date 2026-12-15
python -m bookpacer.due --title "The Midnight Library" --due-date 2026-12-15
python -m bookpacer.due --user-book-id 12345 --clear
```

`user-book-id` is Hardcover `user_books.id`. `book-id` is Hardcover `books.id`.

```bash
curl -u bookpacer:yourpassword -X POST https://your-app-url/api/due \
  --data-urlencode "user_book_id=12345" \
  --data-urlencode "due_date=2026-12-15"
```

## Raspberry Pi

BookPacer on the Pi is the gunicorn service `bookpacer.service`, with its
environment in `/srv/bookpacer/env` (`BOOKPACER_DATA` and the rest). The
reminder timer fires at 9:00 PM America/Chicago. Deploy is pull, env, units.
Do this on the Pi; nothing here restarts that machine for you.

1. See the account and interpreter the app already uses:

```bash
sudo systemctl show bookpacer.service -p User -p Group -p ExecStart -p WorkingDirectory
```

2. If `User` is not `bookpacer`, or the app is not run from
   `/srv/bookpacer/.venv/bin/`, edit `User=`, `Group=`, `WorkingDirectory=`,
   and `ExecStart=` in `deploy/bookpacer-sync.service` and
   `deploy/bookpacer-remind.service` before copying them. Point `ExecStart`
   at that environment's Python (`.../bin/python`, not gunicorn).

3. Put the new code on the Pi (from the BookPacer checkout):

```bash
cd /srv/bookpacer
sudo -u bookpacer git pull
```

Use the same user `bookpacer.service` runs as if it is not `bookpacer`.

4. Append the token to the env file. Do not remove the lines already there.

```bash
sudo tee -a /srv/bookpacer/env >/dev/null <<'EOF'
HARDCOVER_API_TOKEN=your-read-only-token
EOF
```

Leave the env file's owner and mode as they are. `tee` only appends the new line.

5. Install the units and reload systemd:

```bash
sudo cp deploy/bookpacer-sync.service /etc/systemd/system/bookpacer-sync.service
sudo cp deploy/bookpacer-remind.service /etc/systemd/system/bookpacer-remind.service
sudo cp deploy/bookpacer-remind.timer /etc/systemd/system/bookpacer-remind.timer
sudo systemctl daemon-reload
sudo systemctl enable --now bookpacer-remind.timer
sudo systemctl restart bookpacer.service
```

`bookpacer-remind.timer` starts `bookpacer-remind.service` at
`*-*-* 21:00:00 America/Chicago`. That command syncs, then sends the webhook.
`bookpacer-sync.service` is the same sync without Discord, for a manual run.
Restarting `bookpacer.service` is what makes `POST /remind` see the new token.

6. Sync once and read the log:

```bash
sudo systemctl start bookpacer-sync.service
systemctl status bookpacer-sync.service
journalctl -u bookpacer-sync.service -n 50 --no-pager
```

A skip line means the token is missing or Hardcover could not be reached.
The JSON file is unchanged in that case. A summary line means progress was
updated and existing due dates were kept.

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest tests/ -q
```