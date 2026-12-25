import json
import smtplib
from datetime import datetime, timedelta, timezone

import pytest

from app import alert, cli, secrets
from app.config import settings

NOW = datetime(2026, 12, 4, 13, 0, tzinfo=timezone.utc)
ADDRESS, PASSWORD = "owner@example.invalid", "abcd efgh ijkl mnop"


def item(**kw):
    base = {"id": "5b51496d", "institution": "Wealthsimple", "age_hours": 5.0, "refresh": "ok",
            "plaid_status": {"logins": "HEALTHY", "investments_updates": "HEALTHY"}, "error_code": None}
    return base | kw


def report(*items, notes=None):
    return lambda: {"items": list(items), **({"notes": notes} if notes else {})}


class FakeSMTP:
    instances: list["FakeSMTP"] = []

    def __init__(self, host, port, context=None, timeout=None):
        self.host, self.port, self.sent, self.login_args = host, port, [], None
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, user, password):
        self.login_args = (user, password)

    def send_message(self, msg):
        self.sent.append(msg)


@pytest.fixture(autouse=True)
def reset_smtp():
    FakeSMTP.instances = []


@pytest.fixture
def creds():
    secrets._set(alert.ADDRESS_KEY, ADDRESS)
    secrets._set(alert.PASSWORD_KEY, PASSWORD)


def sent():
    return [m for s in FakeSMTP.instances for m in s.sent]


def run(rep, at=NOW, **kw):
    return alert.check_links(now=lambda: at, report=rep, smtp_factory=FakeSMTP, **kw)


def state():
    return json.loads((settings.data_dir / alert.STATE_FILE).read_text())


def test_healthy_items_send_nothing(creds):
    assert run(report(item())) == 0
    assert sent() == []
    assert state() == {}


def test_login_required_emails_at_once_with_the_update_command(creds):
    assert run(report(item(error_code="ITEM_LOGIN_REQUIRED", refresh="failing", age_hours=150))) == 0
    [msg] = sent()
    assert msg["Subject"] == "Wealthsimple link needs a re-login"
    assert msg["From"] == msg["To"] == ADDRESS
    body = msg.get_content()
    assert "link --update 5b51496d" in body and "Trial slot" in body
    assert FakeSMTP.instances[0].login_args == (ADDRESS, "abcdefghijklmnop")  # spaces stripped
    assert (FakeSMTP.instances[0].host, FakeSMTP.instances[0].port) == ("smtp.gmail.com", 465)


def test_same_problem_is_not_repeated_until_the_reminder_is_due(creds):
    rep = report(item(error_code="ITEM_LOGIN_REQUIRED"))
    run(rep)
    run(rep, at=NOW + timedelta(days=1))
    run(rep, at=NOW + timedelta(days=2))
    assert len(sent()) == 1
    run(rep, at=NOW + timedelta(days=alert.REMIND_DAYS))
    assert [m["Subject"] for m in sent()][-1] == "Reminder: Wealthsimple link needs a re-login"


def test_recovery_sends_one_working_again_email(creds):
    run(report(item(error_code="ITEM_LOGIN_REQUIRED")))
    run(report(item()), at=NOW + timedelta(days=1))
    run(report(item()), at=NOW + timedelta(days=2))
    subjects = [m["Subject"] for m in sent()]
    assert subjects == ["Wealthsimple link needs a re-login", "Finance link working again"]
    assert state() == {}


def test_a_run_that_checks_nothing_does_not_claim_a_recovery(creds):
    bad = report(item(error_code="ITEM_LOGIN_REQUIRED"))
    run(bad)
    run(report(notes=["No Plaid keys stored; showing CSV data only."]), at=NOW + timedelta(days=1))
    run(bad, at=NOW + timedelta(days=2))  # still broken, and already reported
    assert [m["Subject"] for m in sent()] == ["Wealthsimple link needs a re-login"]
    run(report(item()), at=NOW + timedelta(days=3))
    assert [m["Subject"] for m in sent()][1:] == ["Finance link working again"]


def test_an_unlinked_item_is_forgotten_without_a_recovery_email(creds):
    run(report(item(error_code="ITEM_LOGIN_REQUIRED"), item(id="0319d160")))
    run(report(item(id="0319d160")), at=NOW + timedelta(days=1))
    assert [m["Subject"] for m in sent()] == ["Wealthsimple link needs a re-login"]
    assert state() == {}


def test_a_blip_does_not_restart_a_reported_problem(creds):
    bad = report(item(error_code="ITEM_LOGIN_REQUIRED"))
    run(bad)
    run(report(item(error_code="ConnectionError")), at=NOW + timedelta(days=1))
    run(bad, at=NOW + timedelta(days=2))
    assert len(sent()) == 1
    run(bad, at=NOW + timedelta(days=alert.REMIND_DAYS))
    assert [m["Subject"] for m in sent()][1:] == ["Reminder: Wealthsimple link needs a re-login"]


def test_recovery_after_a_blip_is_still_announced(creds):
    run(report(item(error_code="ITEM_LOGIN_REQUIRED")))
    run(report(item(error_code="ConnectionError")), at=NOW + timedelta(days=1))
    run(report(item()), at=NOW + timedelta(days=2))
    assert [m["Subject"] for m in sent()][1:] == ["Finance link working again"]
    assert "was ITEM_LOGIN_REQUIRED" in sent()[-1].get_content()


def test_a_second_problem_that_lasts_is_reported_too(creds):
    run(report(item(error_code="ITEM_LOGIN_REQUIRED")))
    down = report(item(error_code="INSTITUTION_DOWN"))
    run(down, at=NOW + timedelta(days=1))
    run(down, at=NOW + timedelta(days=2))
    assert len(sent()) == 2 and "INSTITUTION_DOWN" in sent()[-1].get_content()
    run(down, at=NOW + timedelta(days=3))
    assert len(sent()) == 2


def test_transient_errors_wait_for_a_second_run(creds):
    rep = report(item(error_code="INSTITUTION_DOWN"))
    run(rep)
    assert sent() == []
    run(rep, at=NOW + timedelta(days=1))
    [msg] = sent()
    assert "INSTITUTION_DOWN" in msg.get_content()


def test_a_blip_that_clears_sends_nothing(creds):
    run(report(item(error_code="ConnectionError")))
    run(report(item()), at=NOW + timedelta(days=1))
    assert sent() == []


def test_exception_names_are_reported_as_a_failed_check(creds):
    rep = report(item(error_code="ConnectionError"))
    run(rep)
    run(rep, at=NOW + timedelta(days=1))
    body = sent()[0].get_content()
    assert "CHECK_FAILED" in body and "ConnectionError" not in body


def test_stale_data_without_error_emails(creds):
    run(report(item(age_hours=alert.STALE_HOURS + 1, refresh="failing")))
    [msg] = sent()
    assert "has not updated for 3.0 days" in msg.get_content()


def test_degraded_institution_is_mentioned(creds):
    run(report(item(error_code="ITEM_LOGIN_REQUIRED",
                    plaid_status={"logins": "DEGRADED", "investments_updates": "DEGRADED"})))
    assert "DEGRADED for logins" in sent()[0].get_content()


def test_no_items_at_all_is_a_problem_after_two_runs(creds):
    rep = report(notes=["No Plaid keys stored; showing CSV data only."])
    run(rep)
    run(rep, at=NOW + timedelta(days=1))
    [msg] = sent()
    assert "No Plaid item could be checked" in msg.get_content()


def test_a_crashing_report_counts_as_no_items(creds):
    def boom():
        raise RuntimeError("secret-looking detail")

    run(boom)
    run(boom, at=NOW + timedelta(days=1))
    body = sent()[0].get_content()
    assert "RuntimeError" in body and "secret-looking detail" not in body


def test_dry_run_prints_and_saves_nothing(creds, capsys):
    assert run(report(item(error_code="ITEM_LOGIN_REQUIRED")), dry_run=True) == 0
    assert sent() == []
    assert not (settings.data_dir / alert.STATE_FILE).exists()
    assert "Would send: Wealthsimple link needs a re-login" in capsys.readouterr().out


def test_test_email(creds, capsys):
    assert run(report(), test=True) == 0
    assert sent()[0]["Subject"] == "Finance link alert test"
    assert not (settings.data_dir / alert.STATE_FILE).exists()


def test_missing_credentials_fail_without_saving_state(capsys):
    assert run(report(item(error_code="ITEM_LOGIN_REQUIRED"))) == 1
    assert "set-alert-email" in capsys.readouterr().err
    assert not (settings.data_dir / alert.STATE_FILE).exists()


def test_smtp_auth_failure_never_echoes_the_password(creds, capsys):
    class Refusing(FakeSMTP):
        def login(self, user, password):
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    rc = alert.check_links(now=lambda: NOW, report=report(item(error_code="ITEM_LOGIN_REQUIRED")),
                           smtp_factory=Refusing)
    err = capsys.readouterr().err
    assert rc == 1 and "app password" in err and "abcd" not in err
    assert not (settings.data_dir / alert.STATE_FILE).exists()  # retried on the next run


def test_corrupt_state_file_is_ignored(creds):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / alert.STATE_FILE).write_text("not json")
    assert run(report(item(error_code="ITEM_LOGIN_REQUIRED"))) == 0
    assert len(sent()) == 1


def test_set_alert_email_stores_both_values(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _prompt: ADDRESS)
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt: PASSWORD)
    assert cli.main(["set-alert-email"]) == 0
    assert secrets.backend().get(alert.ADDRESS_KEY) == ADDRESS
    assert secrets.backend().get(alert.PASSWORD_KEY) == "abcdefghijklmnop"
    assert "abcd" not in capsys.readouterr().out


def test_set_alert_email_refuses_blank_values(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _prompt: "not-an-address")
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt: "")
    assert cli.main(["set-alert-email"]) == 1
    assert secrets.backend().get(alert.ADDRESS_KEY) is None


def test_main_parses_check_links(monkeypatch):
    seen = {}
    monkeypatch.setattr(alert, "check_links", lambda **kw: seen.update(kw) or 0)
    assert cli.main(["check-links", "--dry-run"]) == 0
    assert seen == {"dry_run": True, "test": False}


def test_alert_unit_credentials_are_importable_and_match_the_code():
    from pathlib import Path

    deploy = Path(__file__).resolve().parents[1] / "deploy"
    unit = (deploy / "personal-finance-mcp-alert.service").read_text()
    names = [line.split("=", 1)[1].split(":", 1)[0] for line in unit.splitlines()
             if line.startswith("LoadCredentialEncrypted=")]
    allowed = (deploy / "import-credential.sh").read_text()
    assert alert.ADDRESS_KEY in names and alert.PASSWORD_KEY in names
    assert all(n in allowed for n in names)
    assert "ExecStart=/opt/personal-finance-mcp/.venv/bin/python -m app.cli check-links" in unit
    assert "Type=oneshot" in unit
    assert "check-links" in (deploy / "pfmcp").read_text()
    assert "personal-finance-mcp-alert.timer" in (deploy / "setup.sh").read_text()
