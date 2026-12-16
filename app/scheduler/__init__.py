"""Scheduler: APScheduler jobs keyed to the NYSE calendar (America/New_York): news + analysis every 45 min,
entries every 15 min from 09:45, exits every 45 min (+15:50 safety run), reconcile every 10 min, 15:55 cancel, equity snapshots.
Every job runs in safe_job() -> errors go to RunLog, never crash. Started by app/main.py when RUN_SCHEDULER=true.
"""
