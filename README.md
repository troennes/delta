# delta

Monitors web pages and emails you when their **visible content** changes, such as a price,
a version number or a paragraph of text.

delta never compares raw HTML. For each check it:

1. Fetches the page, either with plain HTTP or, for JavaScript-built pages, with headless Chromium.
2. Removes everything a reader doesn't see: `<script>`, `<style>`, comments, `<head>`,
   hidden elements, attributes and class names.
3. Takes the text of the whole page, or only of the elements matching a CSS selector, and
   normalizes the whitespace.
4. Compares that text with the last stored snapshot.

So reordered CSS rules, regenerated class names, changing build comments or new script
bundles do not trigger alerts. Only a change in what you would actually read does.

## Install

Requires [uv](https://docs.astral.sh/uv/).

```sh
cd ~/projects/delta
uv sync --no-dev                  # creates .venv with the dependencies
cp config.example.yaml config.yaml
cp .env.example .env && chmod 600 .env
```

Only needed if a target uses `render: true` (JavaScript pages):

```sh
uv sync --no-dev --extra render
uv run playwright install --with-deps chromium   # --with-deps installs system libraries (asks for sudo)
```

## Email with Gmail

Gmail requires an **App Password**. Your normal password is not accepted over SMTP.

1. Turn on 2-Step Verification for the Google account.
2. Go to <https://myaccount.google.com/apppasswords>, create a password named "delta" and copy
   the 16 characters.
3. Put it in `.env` as `DELTA_SMTP_PASSWORD=...`. Spaces are stripped, so you can paste it as
   Google shows it.
4. Set `user` and `to` in `config.yaml`. Sending to the same address is fine.
5. Check the setup: `uv run delta test-email`

Sending directly to a recipient's mail server without a relay usually fails from a home
connection: ISPs block port 25, and Gmail rejects mail from IPs without SPF/DKIM. Any
authenticated SMTP relay works the same way as Gmail: change `host`, `port` and `user`.

## Commands

```sh
uv run delta run                   # check every target that is due (this is what cron runs)
uv run delta run --force           # check all targets now, ignoring their intervals
uv run delta run --force shop      # check just one target now

uv run delta test shop             # fetch + print the extracted text; saves nothing, emails nothing,
                                   # and says whether it differs from the stored snapshot
uv run delta test shop -s ".price" # try a different selector ('' = whole page)
uv run delta test https://example.com -s h1 --render   # try any URL, no config entry needed
uv run delta test shop --save-html /tmp/page.html      # also save the raw HTML for inspection

uv run delta status                # last check, next due time, snapshot count, failures
uv run delta history shop          # list stored snapshots
uv run delta history shop --show 7 # print the text of snapshot 7
uv run delta history shop --diff 7 # what changed in snapshot 7

uv run delta test-email            # send a test email
```

The global options go before the command: `-c path/to/config.yaml` (default `./config.yaml`,
or `$DELTA_CONFIG`) and `-v` for debug output.

## Schedule with cron

Each target has its own `every:` interval. Run delta often from cron, and each run checks
only the targets that are due:

```sh
crontab -e
```

```cron
*/5 * * * * cd /home/kim/projects/delta && .venv/bin/delta run >> logs/cron.log 2>&1
```

- The cron cadence is the smallest useful `every`. With `*/5`, a `30m` target is checked every
  30 minutes, not more often. Cron firing a few seconds early is tolerated.
- A lock file stops a run from starting while a previous one is still busy.
- Under cron, only warnings and errors go to stderr (`logs/cron.log`). Everything else goes to
  `logs/delta.log`.

## What triggers an email

| Situation | Email |
|---|---|
| First check of a target | none, the baseline is stored |
| Visible text changed | **change** email. Short values (≤ 3 lines) show `Old: … / New: …`; longer text shows a diff of the changed lines. Plain text and HTML versions. |
| Visible text changed, target has `notify_on: added`, and no line is new (lines only removed or reordered) | none, the new snapshot is stored silently |
| Fetch failed `fail_threshold` times in a row (HTTP error, timeout, selector matches nothing, empty page) | one **failure** email |
| Target works again after a failure email | one **recovered** email |

`notify_on: added` suits lists that shrink on their own, such as tour dates that drop off once
they have passed. An email is sent only when the new text has a line that was not in the old
text, including a line that was edited in place (a new venue, "Sold out"). The email still
shows the full diff. Silent changes are logged and kept in `delta history`.

A selector that stops matching, for example after a site redesign, counts as a **failure**,
not as the content being deleted.

If sending a change email fails, the new snapshot is not stored. The change is detected and
emailed again on the next check.

## Debugging

- `logs/delta.log` has one line per check, tagged with the target name:
  `grep '\[shop\]' logs/delta.log`
- `uv run delta -v test shop` shows the HTTP status, redirects, sizes and timings, and how the
  extracted text compares with the stored snapshot.
- `uv run delta -v run --force shop` runs a real check with full debug logging.
- `log_level: DEBUG` in `config.yaml` keeps debug detail in the log file permanently.
- `uv run delta status` shows each failing target with its last error.
- Config mistakes such as a misspelled key or an invalid selector or interval are reported with
  the exact location, and the program exits with code 2.

Common fixes:

- **"selector matched no elements"**: the site changed its markup, or the content is built by
  JavaScript. Run `delta test NAME --render`.
- **"page has no visible text"**: the page is built by JavaScript. Set `render: true`.
- **HTTP 403 / 429**: the site blocks scripted requests. Try `render: true`, or a longer
  `every`.
- **Noisy whole-page target** (dates, "N people viewing"): add a `selector` that covers only the
  part you care about.

## Development

```sh
uv sync --extra render
uv run pytest
```

The tests run real local HTTP and SMTP servers. The browser tests are skipped if Chromium is
not installed.
