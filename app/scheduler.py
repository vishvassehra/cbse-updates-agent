"""In-process scheduler (APScheduler). Runs at MONITOR_CRON_HOURS:MONITOR_CRON_MINUTE in TIMEZONE.
Run exactly one web instance with SCHEDULER_ENABLED=true (or use the CLI from system cron instead).
A database lock also prevents overlapping runs."""
from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from .config import get_settings

log = logging.getLogger(__name__)


def _job():
    from .monitor import run_monitor
    try:
        result = run_monitor(trigger="scheduled")
        log.info("scheduled monitor run: %s", result)
    except Exception:
        log.exception("scheduled monitor run failed")


def start_scheduler() -> BackgroundScheduler:
    s = get_settings()
    sched = BackgroundScheduler(timezone=s.timezone)
    sched.add_job(_job, CronTrigger(hour=s.monitor_cron_hours, minute=s.monitor_cron_minute, timezone=s.timezone),
                  id="cbse-monitor", max_instances=1, coalesce=True, misfire_grace_time=3600, replace_existing=True)
    sched.start()
    log.info("scheduler started: hours=%s minute=%s tz=%s", s.monitor_cron_hours, s.monitor_cron_minute, s.timezone)
    return sched
