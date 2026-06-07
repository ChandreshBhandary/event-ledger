"""
Unit tests for the Account Service in isolation.
"""
import pytest


BASE = "/accounts"


# ────────────────────────────────────────────────────────────────────────────
# Happy-path: apply transactions and check balance
# ────────────────────────────────────────────────────────────────────────────
class TestTransactions:
    async def test_credit_creates_account_and_returns_201(self, account_client):
        resp = await account_client.post(
            f"{BASE}/acct-1/transactions",
            json={
                "eventId": "evt-001",
                "type": "CREDIT",
                "amount": 100.0,
                "currency": "USD",
                "eventTimestamp": "2026-05-01T10:00:00Z",
            },
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["eventId"] == "evt-001"
        assert data["type"] == "CREDIT"
        assert data["amount"] == 100.0

    async def test_debit_returns_201(self, account_client):
        await account_client.post(
            f"{BASE}/acct-2/transactions",
            json={
                "eventId": "evt-100",
                "type": "CREDIT",
                "amount": 200.0,
                "currency": "USD",
                "eventTimestamp": "2026-05-01T10:00:00Z",
            },
        )
        resp = await account_client.post(
            f"{BASE}/acct-2/transactions",
            json={
                "eventId": "evt-101",
                "type": "DEBIT",
                "amount": 50.0,
                "currency": "USD",
                "eventTimestamp": "2026-05-01T11:00:00Z",
            },
        )
        assert resp.status_code == 201

    async def test_idempotency_duplicate_returns_200_no_change(self, account_client):
        payload = {
            "eventId": "evt-idem-1",
            "type": "CREDIT",
            "amount": 75.0,
            "currency": "USD",
            "eventTimestamp": "2026-05-01T10:00:00Z",
        }
        r1 = await account_client.post(f"{BASE}/acct-idem/transactions", json=payload)
        assert r1.status_code == 201

        r2 = await account_client.post(f"{BASE}/acct-idem/transactions", json=payload)
        assert r2.status_code == 200  # duplicate — same original record
        assert r2.json()["eventId"] == "evt-idem-1"

        # Balance must not be doubled
        bal = await account_client.get(f"{BASE}/acct-idem/balance")
        assert bal.json()["balance"] == pytest.approx(75.0)


# ────────────────────────────────────────────────────────────────────────────
# Balance computation
# ────────────────────────────────────────────────────────────────────────────
class TestBalance:
    async def test_balance_credit_minus_debit(self, account_client):
        acct = "acct-bal-1"
        txns = [
            ("evt-b1", "CREDIT", 300.0, "2026-05-01T10:00:00Z"),
            ("evt-b2", "DEBIT", 100.0, "2026-05-01T11:00:00Z"),
            ("evt-b3", "CREDIT", 50.0, "2026-05-01T12:00:00Z"),
        ]
        for eid, typ, amt, ts in txns:
            await account_client.post(
                f"{BASE}/{acct}/transactions",
                json={"eventId": eid, "type": typ, "amount": amt, "currency": "USD", "eventTimestamp": ts},
            )
        resp = await account_client.get(f"{BASE}/{acct}/balance")
        assert resp.status_code == 200
        assert resp.json()["balance"] == pytest.approx(250.0)  # 300+50-100

    async def test_out_of_order_balance_correct(self, account_client):
        """
        Events arrive in reverse chronological order.
        Balance must equal sum(CREDIT) - sum(DEBIT) regardless.
        """
        acct = "acct-ooo"
        # Arrive in reverse order: ts 3, 2, 1
        txns = [
            ("evt-ooo-3", "DEBIT", 20.0, "2026-05-01T12:00:00Z"),
            ("evt-ooo-2", "CREDIT", 80.0, "2026-05-01T11:00:00Z"),
            ("evt-ooo-1", "CREDIT", 100.0, "2026-05-01T10:00:00Z"),
        ]
        for eid, typ, amt, ts in txns:
            await account_client.post(
                f"{BASE}/{acct}/transactions",
                json={"eventId": eid, "type": typ, "amount": amt, "currency": "USD", "eventTimestamp": ts},
            )
        resp = await account_client.get(f"{BASE}/{acct}/balance")
        assert resp.json()["balance"] == pytest.approx(160.0)  # 100+80-20

    async def test_zero_balance_for_unknown_account(self, account_client):
        resp = await account_client.get(f"{BASE}/acct-unknown/balance")
        assert resp.status_code == 200
        assert resp.json()["balance"] == pytest.approx(0.0)


# ────────────────────────────────────────────────────────────────────────────
# Account details
# ────────────────────────────────────────────────────────────────────────────
class TestAccountDetails:
    async def test_get_account_transactions_in_chronological_order(self, account_client):
        acct = "acct-order"
        txns = [
            ("evt-ord-3", "CREDIT", 10.0, "2026-05-03T00:00:00Z"),
            ("evt-ord-1", "CREDIT", 30.0, "2026-05-01T00:00:00Z"),
            ("evt-ord-2", "DEBIT", 20.0, "2026-05-02T00:00:00Z"),
        ]
        for eid, typ, amt, ts in txns:
            await account_client.post(
                f"{BASE}/{acct}/transactions",
                json={"eventId": eid, "type": typ, "amount": amt, "currency": "USD", "eventTimestamp": ts},
            )
        resp = await account_client.get(f"{BASE}/{acct}")
        assert resp.status_code == 200
        ids = [t["eventId"] for t in resp.json()["transactions"]]
        assert ids == ["evt-ord-1", "evt-ord-2", "evt-ord-3"]

    async def test_get_account_404_if_not_found(self, account_client):
        resp = await account_client.get(f"{BASE}/does-not-exist")
        assert resp.status_code == 404


# ────────────────────────────────────────────────────────────────────────────
# Validation
# ────────────────────────────────────────────────────────────────────────────
class TestValidation:
    async def test_invalid_type_rejected(self, account_client):
        resp = await account_client.post(
            f"{BASE}/acct-v/transactions",
            json={
                "eventId": "evt-v1",
                "type": "TRANSFER",
                "amount": 50.0,
                "currency": "USD",
                "eventTimestamp": "2026-05-01T10:00:00Z",
            },
        )
        assert resp.status_code == 422

    async def test_negative_amount_rejected(self, account_client):
        resp = await account_client.post(
            f"{BASE}/acct-v/transactions",
            json={
                "eventId": "evt-v2",
                "type": "CREDIT",
                "amount": -10.0,
                "currency": "USD",
                "eventTimestamp": "2026-05-01T10:00:00Z",
            },
        )
        assert resp.status_code == 422

    async def test_zero_amount_rejected(self, account_client):
        resp = await account_client.post(
            f"{BASE}/acct-v/transactions",
            json={
                "eventId": "evt-v3",
                "type": "CREDIT",
                "amount": 0.0,
                "currency": "USD",
                "eventTimestamp": "2026-05-01T10:00:00Z",
            },
        )
        assert resp.status_code == 422


# ────────────────────────────────────────────────────────────────────────────
# Health check
# ────────────────────────────────────────────────────────────────────────────
class TestHealth:
    async def test_health_returns_ok(self, account_client):
        resp = await account_client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["service"] == "account-service"
        assert data["status"] == "ok"
        assert data["database"] == "ok"
