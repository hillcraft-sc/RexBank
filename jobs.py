"""Scheduled work: sync + dashboard rebuild, and the monthly written review.

Used by server.py (scheduler and "Sync now"). Only one job runs at a time, across all households. Each job works
on the current household (db.use_household); the scheduler runs it for every household in turn (every_household),
so one household's failure never stops the next. Status and log are kept per household.
"""

import contextvars
import datetime
import os
import threading
import time
from pathlib import Path

import branding
import db
import fin
from sources import plaid as plaid_source
import monitor
import notify

ROOT = Path(__file__).parent
ENV = os.environ.get("PLAID_ENV", "production")
_lock = threading.Lock()
_status: dict[int, dict] = {}


def state() -> dict:
    """The current household's job status (what's running, last sync and review, a short log) for the Banks page."""
    hid = db.household_id(ENV)
    return _status.setdefault(hid, {"running": None, "syncing": None, "last_sync": None, "last_sync_ok": None,
                                    "last_review": None, "review_result": None, "log": []})


def busy() -> bool:
    """Whether any job (for any household) is running now."""
    return _lock.locked()


def _log(line: str) -> None:
    stamp = time.strftime("%H:%M:%S")
    st = state()
    st["log"] = (st["log"] + [f"{stamp} {line}"])[-50:]
    print(f"[jobs] household {db.current_household() or ''}: {line}", flush=True)


def start(fn, **kwargs) -> None:
    """Run fn in the background for the current household (the thread takes this request's household with it)."""
    ctx = contextvars.copy_context()
    threading.Thread(target=ctx.run, args=(fn,), kwargs=kwargs, daemon=True).start()


def every_household(fn):
    """A scheduled job that runs fn once per household, each in its own household and none stopping the others."""
    def run_all():
        import households
        for hid in households.ids(ENV):
            try:
                with db.use_household(hid):
                    fn()
            except Exception as e:   # fn reports its own failures; this catches the rest
                print(f"[jobs] household {hid}: {getattr(fn, '__name__', 'job')} crashed: {type(e).__name__}: {e}", flush=True)
    run_all.__name__ = f"every_household({getattr(fn, '__name__', 'job')})"
    return run_all


def run_sync(item_ids=None, notify_on_failure=True, psu=None) -> bool:
    """Sync (all items, or just item_ids) and rebuild the dashboard. False if busy or failed."""
    if not _lock.acquire(blocking=False):
        return False
    status = state()
    status["running"], status["syncing"] = "sync", item_ids  # syncing: None means every bank
    try:
        _log("sync started")
        import households
        if households.may_use(ENV, "plaid"):
            failed = plaid_source.sync_all(ENV, item_ids=item_ids, log=_log)
        else:   # the server's Plaid key isn't offered to this household (any more): its other banks still sync
            failed = 0
            _log("Plaid skipped: not offered to this household on this server")
        if item_ids is None:  # SimpleFIN links are not Plaid items: they sync with a full sync
            from sources import simplefin
            failed += simplefin.sync_all(ENV, log=_log)
            from sources import enablebanking
            failed += enablebanking.sync_all(ENV, log=_log, psu=psu)
        fin.build_dashboard(ENV)
        status["last_sync"], status["last_sync_ok"] = time.strftime("%Y-%m-%d %H:%M"), not failed
        try:
            import households
            households.note_sync(ENV, db.household_id(ENV))
        except Exception as e:
            _log(f"couldn't note the sync time: {type(e).__name__}: {e}")
        try:
            for title in monitor.run_checks(ENV):
                _log(f"alert sent: {title}")
        except Exception as e:
            _log(f"checks failed: {type(e).__name__}: {e}")
        _log("sync finished" + (f" with {len(failed)} failure(s)" if failed else ""))
        if failed and notify_on_failure:
            relogin = [label for label, code in failed if code == "ITEM_LOGIN_REQUIRED"]
            reconnect = [label for label, code in failed if code in ("SIMPLEFIN_AUTH", "EB_AUTH")]
            other = [label for label, code in failed if code not in ("ITEM_LOGIN_REQUIRED", "SIMPLEFIN_AUTH", "EB_AUTH")]
            parts = []
            if reconnect:
                parts.append(f"{', '.join(reconnect)} needs to be connected again (Banks page).")
            if relogin:
                parts.append(f"{', '.join(relogin)} needs you to log in again (Banks page → Repair).")
            if other:
                parts.append(f"Couldn't sync {', '.join(other)}; it will retry tomorrow.")
            notify.send(f"{branding.APP_NAME} sync problem", " ".join(parts), priority="high", tags="warning")
        return not failed
    except Exception as e:  # keep the scheduler alive; report and move on
        _log(f"sync crashed: {type(e).__name__}: {e}")
        notify.send(f"{branding.APP_NAME} sync failed", "The daily sync hit an error. See the server logs.",
                    priority="high", tags="warning")
        return False
    finally:
        status["running"], status["syncing"] = None, None
        _lock.release()


def run_checks() -> None:
    """Hourly self-checks (stale sync, expirations, low balance ahead)."""
    try:
        for title in monitor.run_checks(ENV):
            _log(f"alert sent: {title}")
    except Exception as e:
        _log(f"checks failed: {type(e).__name__}: {e}")


def run_reminders() -> None:
    """Hourly: send any reminder that has come due (see reminders.py)."""
    import classify
    import reminders
    try:
        conn = db.connect(ENV)
        try:
            txns = classify.classify(conn) if conn.execute("SELECT 1 FROM pay_links LIMIT 1").fetchone() else None
            for title in reminders.run(conn, txns=txns, display_name=fin.display_name):
                _log(f"reminder sent: {title}")
        finally:
            conn.close()
    except Exception as e:
        _log(f"reminders failed: {type(e).__name__}: {e}")


def run_quarterly_audit() -> None:
    """Build last quarter's quarterly review if it doesn't exist yet, and say it's ready (no amounts in the message)."""
    import audit_report
    try:
        conn = db.connect(ENV)
        try:
            report, created = audit_report.generate(conn)
        finally:
            conn.close()
        if created:
            n = sum(1 for s in report["suggestions"] if s["severity"] in ("action", "watch"))
            _log(f"quarterly review built: {report['quarter']}")
            notify.send(f"{branding.APP_NAME}: quarterly review ready",
                        f"Your {report['label']} quarterly review is ready" + (f" with {n} thing{'s' if n != 1 else ''} to look at." if n else "."),
                        tags="chart_with_upwards_trend")
    except Exception as e:
        _log(f"quarterly review failed: {type(e).__name__}: {e}")


def run_review(by_hand: bool = False) -> bool:
    """Write the monthly review with the server's AI service (review.py). Skipped quietly when AI is switched
    off or not set up: that is a choice, not a failure, so nobody is told it failed. by_hand: someone pressed the
    button and is watching, so no phone alert. How it ended is left in state()["review_result"] for the page."""
    status = state()
    status["review_result"] = None
    import ai
    import ai_provider
    import review
    conn = db.connect(ENV)
    try:
        ready = ai.review_ready(conn)
    finally:
        conn.close()
    if not ready:
        _log("review skipped: AI is off or not set up")
        status["review_result"] = {"ok": False, "why": "AI is off or not set up."}
        return False
    if not _lock.acquire(blocking=False):
        status["review_result"] = {"ok": False, "why": "Something else is running. Try again in a minute."}
        return False
    status["running"] = "review"
    folder = db.household_dir(ENV)
    try:
        _log("review started")
        try:
            path = review.write(ENV)
            ok, why = True, ""
        except ai_provider.AIError as e:
            ok, why = False, str(e)
        with open(folder / "review.log", "a") as f:
            f.write(f"=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n" + (f"wrote {path.name}" if ok else why) + "\n")
        status["last_review"] = time.strftime("%Y-%m-%d %H:%M") + ("" if ok else " (failed)")
        status["review_result"] = {"ok": ok, "why": why}
        _log("review finished" if ok else f"review failed: {why}")
        if by_hand:
            pass
        elif ok:
            notify.send("Your monthly financial review is ready", "Open the dashboard's Advisor tab to read it.",
                        tags="memo")
        else:
            notify.send("Monthly financial review failed", why, priority="high", tags="warning")
        return ok
    except Exception as e:
        _log(f"review crashed: {type(e).__name__}: {e}")
        status["review_result"] = {"ok": False, "why": "Something went wrong. The server's log has the details."}
        if not by_hand:
            notify.send("Monthly financial review failed", "See the server logs.", priority="high", tags="warning")
        return False
    finally:
        status["running"] = None
        _lock.release()
