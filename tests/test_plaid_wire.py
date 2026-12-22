"""RealPlaid through the real plaid-python client, against a fake Plaid on 127.0.0.1.

The other tests replace the SDK's methods with fakes, so they cannot see a plaid-python release that changes what is
sent or how an answer is read. These do: each call builds the real request, sends it over HTTP and parses the answer
with the SDK's own models. The fake answers hold the fields those models require, and nothing reaches Plaid."""
import json
import threading
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app import plaid_client
from app.plaid_client import PlaidError, RealPlaid

ACCOUNT = {"account_id": "acc1", "mask": "6666", "name": "TFSA", "official_name": None, "type": "investment",
           "subtype": "tfsa", "balances": {"available": 110.5, "current": 23631.98, "limit": None,
                                           "iso_currency_code": "CAD", "unofficial_currency_code": None,
                                           "margin_loan_amount": None}}
ITEM = {"item_id": "item1", "institution_id": "ins_1", "institution_name": "Fake Bank", "webhook": "", "error": None,
        "available_products": ["balance"], "billed_products": ["investments"], "products": ["investments"],
        "consented_products": ["investments"], "consent_expiration_time": None, "update_type": "background",
        "auth_method": None, "created_at": "2026-01-02T03:04:05Z"}


def security(security_id, name, kind):
    return {"security_id": security_id, "name": name, "type": kind, "subtype": kind, "ticker_symbol": name,
            "is_cash_equivalent": kind == "cash", "close_price": 42.15, "close_price_as_of": "2026-12-18",
            "update_datetime": None, "iso_currency_code": "CAD", "unofficial_currency_code": None, "isin": None,
            "cusip": None, "sedol": None, "institution_security_id": None, "institution_id": None,
            "proxy_security_id": None, "market_identifier_code": None, "sector": None, "industry": None,
            "option_contract": None, "fixed_income": None, "cfi_code": None, "figi": None}


def transaction(n, security_id):
    return {"investment_transaction_id": f"t{n}", "account_id": "acc1", "security_id": security_id,
            "date": f"2026-11-{n:02d}", "name": f"BUY {n}", "quantity": 1.5, "amount": 63.22, "price": 42.15,
            "fees": 0, "type": "buy", "subtype": "buy", "iso_currency_code": "CAD", "unofficial_currency_code": None}


SECURITIES = [security("sec1", "FAKE", "etf"), security("sec2", "CUR:CAD", "cash")]
TRANSACTIONS = [transaction(1, "sec1"), transaction(2, "sec1"), transaction(3, "sec2")]
HOLDING = {"account_id": "acc1", "security_id": "sec1", "institution_price": 42.15, "institution_value": 4215,
           "institution_price_as_of": "2026-12-18", "cost_basis": 4000.5, "quantity": 100, "tax_lots": [],
           "iso_currency_code": "CAD", "unofficial_currency_code": None}
PRODUCT_STATUS = {"status": "DEGRADED", "last_status_change": "2026-12-22T15:10:00Z",
                  "breakdown": {"success": 0.9, "error_plaid": 0.01, "error_institution": 0.09}}
LOGIN_REQUIRED = {"error_type": "ITEM_ERROR", "error_code": "ITEM_LOGIN_REQUIRED", "display_message": None,
                  "error_message": "the login details of access-sandbox-abc-123 have changed", "request_id": "e1"}


def answer(path, body):
    if path == "/link/token/create":
        return {"link_token": "link-sandbox-xyz", "expiration": "2026-12-22T23:00:00Z", "request_id": "r1"}
    if path == "/item/public_token/exchange":
        return {"access_token": "access-sandbox-abc", "item_id": "item1", "request_id": "r2"}
    if path == "/accounts/get":
        return {"accounts": [ACCOUNT], "item": ITEM, "request_id": "r3"}
    if path == "/investments/holdings/get":
        return {"accounts": [ACCOUNT], "holdings": [HOLDING], "securities": SECURITIES, "item": ITEM,
                "request_id": "r4"}
    if path == "/investments/transactions/get":
        page = TRANSACTIONS[body["options"]["offset"]:][:2]
        return {"accounts": [ACCOUNT], "item": ITEM, "investment_transactions": page, "request_id": "r5",
                "securities": [s for s in SECURITIES if s["security_id"] in {t["security_id"] for t in page}],
                "total_investment_transactions": len(TRANSACTIONS)}
    if path == "/item/get":
        updates = {"last_successful_update": "2026-12-22T10:00:00Z", "last_failed_update": None}
        return {"item": ITEM, "request_id": "r6",
                "status": {"investments": updates, "transactions": None, "last_webhook": None}}
    if path == "/institutions/get_by_id":
        return {"request_id": "r7", "institution": {
            "institution_id": "ins_1", "name": "Fake Bank", "products": ["investments"], "country_codes": ["CA"],
            "routing_numbers": [], "oauth": True, "connection_availability": "SUPPORTED",
            "status": {"item_logins": PRODUCT_STATUS, "investments_updates": PRODUCT_STATUS}}}
    if path == "/item/remove":
        return {"request_id": "r8"}
    raise AssertionError(f"unexpected Plaid path {path}")


@pytest.fixture
def wire(monkeypatch):
    """(RealPlaid, requests the fake received, switch that makes the fake answer 400 ITEM_LOGIN_REQUIRED)."""
    seen, failing = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, body, {k.lower(): v for k, v in self.headers.items()}))
            status, payload = (400, LOGIN_REQUIRED) if failing else (200, answer(self.path, body))
            raw = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(plaid_client.plaid.Environment, "Sandbox", f"http://127.0.0.1:{server.server_port}")
    yield RealPlaid("sandbox", ["CA"], client_id="cid", secret="sec"), seen, failing
    server.shutdown()
    server.server_close()
    thread.join()


def test_requests_on_the_wire(wire):
    real, seen, _ = wire
    assert real.create_link_token() == "link-sandbox-xyz"
    assert real.create_link_token("access-sandbox-abc") == "link-sandbox-xyz"
    assert real.exchange_public_token("public-sandbox-1") == ("access-sandbox-abc", "item1")
    real.accounts_get("access-sandbox-abc")
    real.investments_holdings_get("access-sandbox-abc")
    real.investments_transactions_get("access-sandbox-abc", date(2026, 11, 1), date(2026, 12, 1))
    real.item_get("access-sandbox-abc")
    real.institution_status("ins_1")
    assert real.item_remove("access-sandbox-abc") is None

    link = {"client_name": "personal-finance-mcp", "language": "en", "country_codes": ["CA"],
            "user": {"client_user_id": "owner"}}
    token = {"access_token": "access-sandbox-abc"}
    window = {"start_date": "2026-11-01", "end_date": "2026-12-01"}
    assert [(path, body) for path, body, _ in seen] == [
        ("/link/token/create", link | {"products": ["investments"]}),
        ("/link/token/create", link | token),
        ("/item/public_token/exchange", {"public_token": "public-sandbox-1"}),
        ("/accounts/get", token),
        ("/investments/holdings/get", token),
        ("/investments/transactions/get", token | window | {"options": {"count": 500, "offset": 0}}),
        ("/investments/transactions/get", token | window | {"options": {"count": 500, "offset": 2}}),
        ("/item/get", token),
        ("/institutions/get_by_id", {"institution_id": "ins_1", "country_codes": ["CA"],
                                     "options": {"include_status": True}}),
        ("/item/remove", token),
    ]
    for _, _, headers in seen:
        assert (headers["plaid-client-id"], headers["plaid-secret"]) == ("cid", "sec")
        assert headers["plaid-version"] == "2020-09-14"
        assert headers["content-type"] == "application/json"


def test_answers_come_back_as_plain_data(wire):
    real, _, _ = wire
    account = real.accounts_get("access-sandbox-abc")["accounts"][0]
    assert (account["type"], account["subtype"]) == ("investment", "tfsa")  # plain strings, not SDK enum objects
    assert account["balances"]["current"] == 23631.98 and account["balances"]["iso_currency_code"] == "CAD"

    holdings = real.investments_holdings_get("access-sandbox-abc")
    assert holdings["holdings"][0]["quantity"] == 100 and holdings["holdings"][0]["cost_basis"] == 4000.5
    assert holdings["securities"][0]["close_price_as_of"] == date(2026, 12, 18)
    assert [s["type"] for s in holdings["securities"]] == ["etf", "cash"]

    history = real.investments_transactions_get("access-sandbox-abc", date(2026, 11, 1), date(2026, 12, 1))
    assert [t["investment_transaction_id"] for t in history["investment_transactions"]] == ["t1", "t2", "t3"]
    assert [s["security_id"] for s in history["securities"]] == ["sec1", "sec2"]
    assert history["investment_transactions"][0]["date"] == date(2026, 11, 1)
    assert history["investment_transactions"][0]["type"] == "buy"

    item = real.item_get("access-sandbox-abc")
    assert item["item"]["institution_id"] == "ins_1"
    updated = item["status"]["investments"]["last_successful_update"]
    assert isinstance(updated, datetime) and updated.utcoffset() is not None

    status = real.institution_status("ins_1")["institution"]["status"]
    assert status["item_logins"]["status"] == "DEGRADED"
    assert status["investments_updates"]["breakdown"]["success"] == 0.9


def test_plaid_error_answer_is_translated(wire):
    real, _, failing = wire
    failing.append(True)
    with pytest.raises(PlaidError) as caught:
        real.accounts_get("access-sandbox-abc")
    assert caught.value.code == "ITEM_LOGIN_REQUIRED"
    assert "login details" in caught.value.message and "access-sandbox" not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
