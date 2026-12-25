"""Daily link check for the server: email the owner when a linked Plaid item needs attention.

Run once a day by personal-finance-mcp-alert.timer as `python -m app.cli check-links`. It builds the same backend as
the tools, reads `tools.health`, and decides per item whether something is wrong:

- an error code that needs the owner (ITEM_LOGIN_REQUIRED and the other ITEM_ codes): email at once;
- any other error (a Plaid outage, a timeout): email only if it is still there on the next run, so one blip is quiet;
- data older than STALE_HOURS with no error code: email at once (Plaid refreshes have quietly failed for days before).

An unchanged problem is emailed again every REMIND_DAYS, and one "working again" email follows a recovery, which only a
run that checked the item can see. One blip on top of a reported problem changes neither. State is a
small JSON file in DATA_DIR holding short item ids, problem codes and dates only.

Email goes from the owner's Gmail to itself over SMTPS (smtp.gmail.com:465) with a Google app password. Both values are
secrets (systemd credentials on the server, the keychain locally), stored with `set-alert-email`. An email carries the
short item id, institution name, error code, data age and the fix command: never balances, holdings, account ids or
tokens.
"""
import json
import re
import smtplib
import ssl
import sys
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Callable

from app import secrets
from app.config import settings

STALE_HOURS = 72
REMIND_DAYS = 3
SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 465
ADDRESS_KEY, PASSWORD_KEY = "alert_gmail_address", "alert_gmail_app_password"
SET_CMD = "python -m app.cli set-alert-email (on the server: sudo pfmcp set-alert-email)"
STATE_FILE = "alert_state.json"
SETUP_ID = "setup"  # pseudo item for "no item could be checked at all"
# laptop command: the laptop keeps its copy of the access token, and update mode leaves the token unchanged
FIX_CMD = "py -3.12 -m uv run python -m app.cli link --update {short}"
_PLAID_CODE = re.compile(r"^[A-Z][A-Z0-9_]+$")


def _needs_owner(code: str) -> bool:
    """Codes only the owner can fix. Everything else (outages, rate limits, exceptions) may clear on its own."""
    return code.startswith("ITEM_") or code in {"INVALID_ACCESS_TOKEN", "ACCESS_NOT_GRANTED", "NO_ACCOUNTS",
                                                "USER_SETUP_REQUIRED", "INVALID_CREDENTIALS"}


def problems(report: dict) -> dict[str, dict]:
    """{short_id: problem} from a health() result. A problem has code, urgent and text; healthy items are absent."""
    found: dict[str, dict] = {}
    items = report.get("items") or []
    if not items:
        notes = " ".join(report.get("notes") or []) or "health returned no items."
        return {SETUP_ID: {"code": "NO_ITEMS", "urgent": False, "institution": "",
                           "text": f"No Plaid item could be checked. {notes}"}}
    for item in items:
        short = str(item.get("id") or "?")
        institution = str(item.get("institution") or "your institution")
        code = str(item.get("error_code") or "")
        age = item.get("age_hours")
        status = item.get("plaid_status") or {}
        context = ""
        if any(status.get(k) in ("DEGRADED", "DOWN") for k in ("logins", "investments_updates")):
            context = (f" Plaid also reports {institution} as {status.get('logins')} for logins and "
                       f"{status.get('investments_updates')} for investment updates, so a fix may not work until "
                       "that clears.")
        if code == "ITEM_LOGIN_REQUIRED":
            text = (f"Your {institution} link (Plaid item {short}) needs you to sign in again. On the laptop, in "
                    f"the personal-finance-mcp folder, run:\n\n    {FIX_CMD.format(short=short)}\n\nUse --update: a "
                    "plain link creates a new Item and uses another Plaid Trial slot.")
        elif code:
            if not _PLAID_CODE.match(code):
                code = "CHECK_FAILED"  # an exception type name: say only that the check failed
            text = (f"Your {institution} link (Plaid item {short}) reports error {code}. Ask Claude to run the "
                    "finance health tool for details.")
        elif isinstance(age, (int, float)) and age >= STALE_HOURS:
            code = "STALE"
            text = (f"Your {institution} data (Plaid item {short}) has not updated for {round(age / 24, 1)} days. "
                    "Plaid reports no error, so its background refresh is failing.")
        else:
            continue
        urgent = code == "STALE" or (code != "CHECK_FAILED" and _needs_owner(code))
        found[short] = {"code": code, "urgent": urgent, "institution": institution, "text": text + context}
    return found


def _load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def plan(found: dict[str, dict], checked: set[str], state: dict, now: datetime) -> tuple[list[dict], dict]:
    """(messages to send, new state). found is problems(); checked holds the id of every item in the report, healthy
    or not. Each message has subject and body."""
    messages, new_state = [], {}
    for short, prob in found.items():
        prev = state.get(short) or {}
        same = prev.get("code") == prob["code"]
        repeated = same or prev.get("blip") == prob["code"]
        if not prob["urgent"] and not repeated:
            # first sighting of a problem that may clear on its own: wait one run. A problem that was already
            # reported stays on record, so its return is not news and its recovery still is.
            new_state[short] = ({**prev, "blip": prob["code"]} if prev.get("sent")
                                else {"code": prob["code"], "first_seen": now.isoformat(), "sent": None})
            continue
        entry = {"code": prob["code"], "first_seen": prev.get("first_seen") if same else now.isoformat(),
                 "sent": prev.get("sent") if same else None}
        last = _parse(entry["sent"])
        if last is None or now - last >= timedelta(days=REMIND_DAYS):
            what = "needs a re-login" if prob["code"] == "ITEM_LOGIN_REQUIRED" else "needs attention"
            subject = ("Reminder: " if last is not None else "") + f"{prob['institution'] or 'Plaid'} link {what}"
            messages.append({"subject": subject, "body": prob["text"]})
            entry["sent"] = now.isoformat()
        new_state[short] = entry
    for short, prev in state.items():
        if short in found:
            continue
        if not checked and short != SETUP_ID:  # nothing could be checked: this says nothing about the item
            new_state[short] = prev
        elif prev.get("sent") and (short == SETUP_ID or short in checked):  # it was reported, and it is fine now
            label = "Plaid check" if short == SETUP_ID else f"Plaid item {short}"
            messages.append({"subject": "Finance link working again",
                             "body": f"{label} is healthy again (was {prev.get('code')}). Nothing to do."})
        # any other item is no longer linked: forget it
    return messages, new_state


def _parse(value) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def _credentials() -> tuple[str, str]:
    address = (secrets.backend().get(ADDRESS_KEY) or "").strip()
    password = (secrets.backend().get(PASSWORD_KEY) or "").replace(" ", "").strip()
    if not address or not password:
        raise secrets.MissingSecret(f"Alert email is not set up. Run: {SET_CMD}")
    return address, password


def send(messages: list[dict], smtp_factory: Callable = smtplib.SMTP_SSL) -> None:
    """Send each message from the owner's Gmail to itself. Errors name the failure type, never a credential."""
    if not messages:
        return
    address, password = _credentials()
    with smtp_factory(SMTP_HOST, SMTP_PORT, context=ssl.create_default_context(), timeout=30) as smtp:
        smtp.login(address, password)
        for m in messages:
            msg = EmailMessage()
            msg["From"] = msg["To"] = address
            msg["Subject"] = m["subject"]
            msg.set_content(m["body"] + "\n\n(Daily check by personal-finance-mcp on the server.)\n")
            smtp.send_message(msg)


def _health_report() -> dict:
    from app import server, tools

    backend = server.open_backend()
    try:
        return tools.health(backend)
    finally:
        backend.close()


def check_links(dry_run: bool = False, test: bool = False, now: Callable[[], datetime] | None = None,
                report: Callable[[], dict] = _health_report, smtp_factory: Callable = smtplib.SMTP_SSL) -> int:
    """The timer's entry point. --dry-run prints what would be sent; --test sends one test email. Neither saves state."""
    clock = now() if now else datetime.now(timezone.utc)
    if test:
        try:
            send([{"subject": "Finance link alert test",
                   "body": "Test email from the daily Plaid link check. Alerts will arrive like this."}], smtp_factory)
        except (secrets.MissingSecret, OSError, smtplib.SMTPException) as exc:
            print(_failure(exc), file=sys.stderr)
            return 1
        print("Sent a test email.")
        return 0
    try:
        health = report()
    except Exception as exc:  # the store or secrets could not be opened at all
        health = {"items": [], "notes": [f"The check could not start ({type(exc).__name__})."]}
    path = settings.data_dir / STATE_FILE
    state = _load_state(path)
    checked = {str(i.get("id") or "?") for i in health.get("items") or []}
    messages, new_state = plan(problems(health), checked, state, clock)
    if dry_run:
        for m in messages:
            print(f"Would send: {m['subject']}\n{m['body']}\n")
        print(f"{len(messages)} email(s) would be sent; state not saved.")
        return 0
    try:
        send(messages, smtp_factory)
    except (secrets.MissingSecret, OSError, smtplib.SMTPException) as exc:
        print(_failure(exc), file=sys.stderr)
        return 1  # state is not saved, so the next run tries again
    _save_state(path, new_state)
    print(f"Checked {len(health.get('items') or [])} item(s); sent {len(messages)} email(s).")
    return 0


def _failure(exc: Exception) -> str:
    if isinstance(exc, secrets.MissingSecret):
        return str(exc)
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "Gmail refused the login: check the address and app password (set-alert-email)."
    return f"Sending the alert email failed ({type(exc).__name__})."
