# Repository Guidelines

## Project Structure

This repository contains the cloud scanner and Telegram bot for giveaway and
promo monitoring. `scanner_cloud.py` handles Telegram, Twitch, and VK events.
`referral_poller.py` polls Upgrader and Caser raffle APIs independently of live
messages. `bot.py`, `admin.py`, and `web.py` provide the Telegram bot,
administration UI, webhook, and Render lifecycle. OCR and giveaway-specific
logic lives in `promo_ocr.py`, `cloud_ocr.py`, `magic_giveaways.py`, and
`dogdrop_giveaways.py`. Tests are colocated with the modules as `test_*.py`.

## Development Commands

Run the full test suite from this directory:

```powershell
python -m unittest discover -v
```

Compile the scanner modules before deployment:

```powershell
python -m py_compile scanner_cloud.py referral_poller.py web.py
```

Run the service locally only with the required environment variables configured:

```powershell
python web.py
```

Render uses `python build.py` followed by `python web.py` as defined in
`render.yaml`.

## Coding Style

Use Python 3.11, four-space indentation, and descriptive `snake_case` names.
Keep network work asynchronous and use bounded concurrency. SQLite writes must
use short transactions and parameterized SQL. Environment variables hold all
credentials. Keep user-facing messages in the existing Russian style and avoid
logging bot tokens, sessions, or raw secrets.

## Testing Guidelines

Use `unittest` and name tests `test_<behavior>`. Add regression coverage for
deduplication, retry behavior, routing, and persistence when changing scanner
logic. Run the focused test first, then the full suite before deployment.

## Commits and Pull Requests

Use concise imperative commit subjects such as `Add autonomous raffle polling`.
Pull requests should describe behavior changes, database migrations, and
operational settings. Include test commands and any Render environment changes.

## Configuration and Security

Never commit `.env` files, Telegram sessions, API keys, or database URLs.
Production state is restored through the encrypted checkpoint configured in
`web.py`. Changes to schema must remain backward-compatible with the restored
SQLite snapshot.
