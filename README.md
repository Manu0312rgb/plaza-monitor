# Plaza Monitor

Automated monitor and auto-responder for [Plaza Resident Services](https://plaza.newnewnew.space/en/), built to run on GitHub Actions with Telegram notifications and persistent state in `plaza_seen.sqlite3`.

## Setup on GitHub

### 1. Add Repository Secrets
Go to **Settings → Secrets and variables → Actions → New repository secret** and add:

| Secret | Value |
| --- | --- |
| `PLAZA_USERNAME` | Your Plaza username |
| `PLAZA_PASSWORD` | Your Plaza password |
| `PLAZA_TELEGRAM_BOT_TOKEN` | Your Telegram bot token from `@BotFather` |
| `PLAZA_TELEGRAM_CHAT_ID` | Your Telegram chat ID |

### 2. Test the Workflows (Actions Tab)
Run the three workflows manually in this order from the **Actions** tab:

1. **Test Telegram** — confirm you receive the test message in Telegram.
2. **Plaza login test** — verify headless login to Plaza succeeds (if it fails, check the uploaded `debug` artifact).
3. **Plaza monitor** — click **Run workflow** with `dry_run: true` and `loop_minutes: "0"` first to check listing discovery without clicking **Reply**, then run once with `dry_run: false` and `loop_minutes: "0"`.

### 3. Schedule Hourly Runs
The monitor workflow loops for `58` minutes by default (polling every `16±1s`). Trigger it once every hour from an external cron service (such as `cron-job.org`):

- **Method:** `POST`
- **URL:** `https://api.github.com/repos/Manu0312rgb/plaza-monitor/actions/workflows/monitor.yml/dispatches`
- **Headers:**
  - `Accept: application/vnd.github+json`
  - `Authorization: Bearer <fine-grained GitHub PAT with Actions: Read and write>`
  - `Content-Type: application/json`
- **Body:** `{"ref":"main"}`

## Customizing Search Filters

Filters are configured near the top of [`plaza_monitor.py`](plaza_monitor.py):

- `LOCATIONS`: defaults to `["Delft-Nederland%2B-%2BZuid-Holland"]`. Select locations on Plaza's search page and copy their `locatie=...` value from the URL.
- `SORT` (`PLAZA_SORT` env var): defaults to `gesorteerd-op=zoekprofiel`.

## Local Testing

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium

# Run automated tests
python3 -m unittest discover -s tests -v

# Test login locally with visible browser
PLAZA_USERNAME="you" PLAZA_PASSWORD="secret" PLAZA_HEADLESS=0 python plaza_monitor.py --login-only

# Dry-run scan (no Reply clicks)
PLAZA_USERNAME="you" PLAZA_PASSWORD="secret" PLAZA_HEADLESS=0 PLAZA_AUTO_RESPOND=0 python plaza_monitor.py
```
