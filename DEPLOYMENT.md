# Deployment guide

## 1. Where to host

On 29 Dec 2026 all three CBSE pages and their PDFs answered HTTP 200 from a non-Indian cloud
session (see LIVE_VALIDATION.md), so any small server works; it must be able to install Tesseract.
If CBSE later refuses your server, move to an India region (AWS ap-south-1, GCP asia-south1,
Azure Central India). A 1 vCPU / 2 GB VM is enough. Before anything else, run from that server:

```bash
python -m app.cli check-sources
```

Each enabled source should show HTTP 200 and a non-zero number of document links.

## 2. Install (Docker)

```bash
git clone <your private repo> cbse-updates-agent && cd cbse-updates-agent
cp .env.example .env        # fill in the values below
export POSTGRES_PASSWORD=$(python3 -c "import secrets;print(secrets.token_urlsafe(24))")
docker compose up -d --build
docker compose exec app python -m app.cli hash-password   # paste the result into .env, then: docker compose up -d
```

Required in `.env` for production:

| Variable | Value |
|---|---|
| `APP_ENV` | `production` (refuses to start with missing secrets; disables the mock HTTP endpoint and demo mode) |
| `BASE_URL` | your HTTPS URL, e.g. `https://cbse-updates.okiedokiepay.com` |
| `SECRET_KEY` | 48+ random characters |
| `ADMIN_PASSWORD_HASH` | from `hash-password` |
| `SESSION_COOKIE_SECURE` | `true` |
| `ANTHROPIC_API_KEY` | from the Claude Console (platform.claude.com) |
| `APPROVER_EMAILS` | your address |

Keep `EMAIL_MODE=test` and `PUBLISH_MODE=mock` until you have tested the flow on the server.

## 3. HTTPS

Put Caddy or Nginx in front of `127.0.0.1:8000`. Caddy example:

```
cbse-updates.okiedokiepay.com {
    reverse_proxy 127.0.0.1:8000
    rate_limit /login 10r/m   # with the caddy-ratelimit plugin, or use fail2ban
}
```

Restrict access further with an IP allow-list or SSO in front if you can.

## 4. Scheduler

The app runs the monitor at `MONITOR_CRON_HOURS` (default 9,17) in `TIMEZONE` (Asia/Kolkata).
Run **one** app container with `SCHEDULER_ENABLED=true` (the compose file runs one with one worker).
To use system cron instead, set `SCHEDULER_ENABLED=false` and add:

```
0 9,17 * * *  cd /srv/cbse-updates-agent && docker compose exec -T app python -m app.cli monitor
```

A database lock prevents overlapping runs either way. `GET /health` reports the last run time
for uptime monitoring.

## 5. Real email

Set `EMAIL_MODE=smtp` and `SMTP_HOST/PORT/USERNAME/PASSWORD`, e.g. Amazon SES (ap-south-1) or a
Google Workspace SMTP relay. Send yourself one test batch with **Fetch now** before relying on it.
Review links expire after `REVIEW_LINK_TTL_HOURS` and still need you to sign in.

## 6. Switching on the real Academic App API

1. Update `build_payload()` in `app/publisher.py` to the real contract; check the JSON preview.
2. Confirm the API honours the `Idempotency-Key` header (or tell us which field it de-duplicates on).
3. Confirm what a success response looks like (`SUCCESS_STATUSES` is 200/201).
4. Test against a staging endpoint first:
   `PUBLISH_MODE=http PUBLISH_REAL_ENABLED=true PUBLISH_API_URL=<staging> PUBLISH_AUTH_VALUE="Bearer <token>"`.
5. Only then point it at production. Already-approved items are not re-sent automatically.

## 7. Backups

* `docker compose exec db pg_dump -U cbse cbse_updates | gzip > backup-$(date +%F).sql.gz` daily.
* Back up the `appdata` volume (stored PDFs and the test outbox).

## 8. Operations checklist

* Sources page: each source should show `ok` twice a day. `error` with HTTP 403/timeout usually
  means the site is refusing the server; `ok` with 0 links means the page layout changed.
* Dashboard: "Publication failed" items need a look; "uncertain" ones should be checked in the
  Academic App before you press Retry.
