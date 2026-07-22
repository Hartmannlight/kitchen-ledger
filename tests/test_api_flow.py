import os
from pathlib import Path

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///./data/test-kitchen.db")
os.environ.setdefault("AUTH_MODE", "demo")
os.environ.setdefault("ENVIRONMENT", "test")
os.environ["SPARKY_URL"] = ""
os.environ["SPARKY_API_KEY"] = ""
os.environ["TANDOOR_URL"] = ""
os.environ["TANDOOR_TOKEN"] = ""
os.environ["OPENAI_API_KEY"] = ""

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


def test_complete_cooking_and_one_time_qr_claim():
    db_path = Path("data/test-kitchen.db")
    if db_path.exists():
        db_path.unlink()
    with TestClient(app) as client:
        boot = client.get("/api/bootstrap").json()
        products = {p["name"]: p for p in boot["products"]}
        created = client.post("/api/sessions", json={"recipe_id": "demo-tomato-pasta", "vessels": [{"plan_key": "pot", "name": "Nudeltopf", "kind": "pot", "tare_g": 100}, {"plan_key": "pan", "name": "Soßenpfanne", "kind": "pan", "tare_g": 200}]}).json()
        session_id = created["id"]
        vessels = {v["plan_key"]: v for v in created["vessels"]}

        for product, vessel, grams in [("Nudeln", "pot", 250), ("Tomaten", "pan", 400), ("Olivenöl", "pan", 20)]:
            response = client.post(f"/api/sessions/{session_id}/ingredients", json={"product_id": products[product]["id"], "vessel_id": vessels[vessel]["id"], "grams": grams})
            assert response.status_code == 200

        response = client.post(f"/api/sessions/{session_id}/transfer", json={"source_vessel_id": vessels["pot"]["id"], "target_vessel_id": vessels["pan"]["id"], "grams": 250})
        assert response.status_code == 200
        assert client.post(f"/api/vessels/{vessels['pot']['id']}/finalize", json={"gross_weight_g": 100}).status_code == 200
        finished = client.post(f"/api/vessels/{vessels['pan']['id']}/finalize", json={"gross_weight_g": 750}).json()
        pan = next(v for v in finished["vessels"] if v["plan_key"] == "pan")
        assert pan["remaining_mass_g"] == 550

        serving = client.post("/api/servings", json={"session_id": session_id, "items": [{"vessel_id": pan["id"], "grams": 110}]}).json()
        assert serving["kcal"] > 0
        reserved_pan = next(v for v in client.get(f"/api/sessions/{session_id}").json()["vessels"] if v["id"] == pan["id"])
        assert reserved_pan["remaining_mass_g"] == 550
        token = serving["token"]
        assert client.post("/auth/demo/1").status_code == 200
        claimed = client.post(f"/api/claims/{token}/claim")
        assert claimed.status_code == 200
        assert claimed.json()["charged_cents"] > 0
        claimed_pan = next(v for v in client.get(f"/api/sessions/{session_id}").json()["vessels"] if v["id"] == pan["id"])
        assert claimed_pan["remaining_mass_g"] == 440
        assert client.post(f"/api/claims/{token}/claim").status_code == 409
        completed = client.post(
            f"/api/sessions/{session_id}/complete",
            json={"disposition": "discard", "note": "Testabschluss"},
        )
        assert completed.json()["status"] == "done"


def test_barcode_lookup_and_manual_receipt_confirmation():
    with TestClient(app) as client:
        product = client.get("/api/products?barcode=4000000000018").json()[0]
        before = product["stock_g"]
        files = {"file": ("bon.jpg", b"not-a-real-image", "image/jpeg")}
        receipt = client.post("/api/receipts", files=files).json()
        response = client.post(f"/api/receipts/{receipt['id']}/confirm", json={"lines": [{"name": "Nudeln", "barcode": "4000000000018", "quantity_g": 500, "total_cost_cents": 199, "kcal_per_100g": 350}]})
        assert response.status_code == 200
        assert client.get("/api/products?barcode=4000000000018").json()[0]["stock_g"] == pytest.approx(before + 500)


def test_receipt_handoff_credits_user_and_imports_inventory():
    with TestClient(app) as client:
        assert client.post("/auth/demo/1").status_code == 200
        before_balance = client.get("/api/me").json()["balance_cents"]
        handoff = client.post("/api/handoffs", json={"kind": "receipt"}).json()
        upload = client.post(
            f"/api/handoffs/{handoff['token']}/receipt",
            files={"file": ("bon.jpg", b"not-an-image", "image/jpeg")},
        )
        assert upload.status_code == 200
        confirmed = client.post(
            f"/api/handoffs/{handoff['token']}/receipt/confirm",
            json={"lines": [{"name": "Haferdrink", "quantity_g": 1000, "total_cost_cents": 229}]},
        )
        assert confirmed.status_code == 200
        assert confirmed.json()["balance_cents"] == before_balance + 229
        assert client.get("/api/products?q=Haferdrink").json()[0]["stock_g"] == 1000
        assert client.post(f"/api/handoffs/{handoff['token']}/receipt/confirm", json={"lines": []}).status_code == 409


def test_receipt_multiplier_price_check_deposit_and_barcode_memory(monkeypatch):
    first_extraction = {
        "lines": [
            {
                "name": "Alias Haferdrink",
                "receipt_name": "ALIAS HAFER 1L",
                "barcode": None,
                "quantity": 6,
                "unit_quantity_g": 1000,
                "quantity_g": 6000,
                "unit_cost_cents": 199,
                "total_cost_cents": 1194,
            }
        ],
        "ignored_lines": [{"name": "PFAND", "total_cost_cents": 150, "reason": "deposit"}],
        "receipt_total_cents": 1344,
        "warnings": [],
    }
    monkeypatch.setattr("app.main.extract_receipt", lambda *_args: (first_extraction, "review"))
    with TestClient(app) as client:
        assert client.post("/auth/demo/1").status_code == 200
        before_balance = client.get("/api/me").json()["balance_cents"]
        handoff = client.post("/api/handoffs", json={"kind": "receipt"}).json()
        analyzed = client.post(
            f"/api/handoffs/{handoff['token']}/receipt",
            files={"file": ("bon.jpg", b"image", "image/jpeg")},
        ).json()
        assert analyzed["engine"] == "openai-vision"
        assert analyzed["price_check"]["ok"] is True
        confirmed = client.post(
            f"/api/handoffs/{handoff['token']}/receipt/confirm",
            json={
                "lines": analyzed["lines"],
                "ignored_lines": analyzed["ignored_lines"],
                "receipt_total_cents": analyzed["receipt_total_cents"],
            },
        )
        assert confirmed.status_code == 200
        assert confirmed.json()["credited_cents"] == 1344
        assert confirmed.json()["balance_cents"] == before_balance + 1344
        stored_product = client.get("/api/products?q=Alias Haferdrink").json()[0]
        assert stored_product["stock_g"] == 6000
        assert client.get("/api/products?q=PFAND").json() == []

        async def fake_lookup(_settings, barcode):
            return {
                "barcode": barcode,
                "name": "Alias Haferdrink",
                "brand": "Testmarke",
                "image_url": None,
                "nutrition": {"kcal_per_100g": 0, "protein_per_100g": 0, "carbs_per_100g": 0, "fat_per_100g": 0},
            }

        monkeypatch.setattr("app.main.lookup_openfoodfacts", fake_lookup)
        linked = client.put(
            f"/api/products/{stored_product['id']}/barcode",
            json={"barcode": "9876500000001"},
        )
        assert linked.status_code == 200

        second_extraction = {
            "lines": [
                {
                    "name": "Noch unbekannt",
                    "receipt_name": "ALIAS HAFER 1L",
                    "barcode": None,
                    "quantity": 1,
                    "unit_quantity_g": 1000,
                    "quantity_g": 1000,
                    "unit_cost_cents": 199,
                    "total_cost_cents": 199,
                }
            ],
            "ignored_lines": [],
            "receipt_total_cents": 199,
            "warnings": [],
        }
        monkeypatch.setattr("app.main.extract_receipt", lambda *_args: (second_extraction, "review"))
        next_handoff = client.post("/api/handoffs", json={"kind": "receipt"}).json()
        remembered = client.post(
            f"/api/handoffs/{next_handoff['token']}/receipt",
            files={"file": ("bon2.jpg", b"image", "image/jpeg")},
        ).json()["lines"][0]
        assert remembered["barcode"] == "9876500000001"
        assert remembered["name"] == "Alias Haferdrink"
        assert remembered["matched_from_history"] is True


def test_private_withdrawal_is_charged_once_and_decrements_stock():
    with TestClient(app) as client:
        assert client.post("/auth/demo/2").status_code == 200
        product = client.get("/api/products?q=Paprika").json()[0]
        balance_before = client.get("/api/me").json()["balance_cents"]
        handoff = client.post(
            "/api/handoffs",
            json={"kind": "withdrawal", "items": [{"product_id": product["id"], "grams": 100}]},
        ).json()
        result = client.post(f"/api/handoffs/{handoff['token']}/withdrawal/confirm")
        assert result.status_code == 200
        assert result.json()["balance_cents"] < balance_before
        assert client.get("/api/products?q=Paprika").json()[0]["stock_g"] == pytest.approx(product["stock_g"] - 100)
        assert client.post(f"/api/handoffs/{handoff['token']}/withdrawal/confirm").status_code == 409


def test_full_withdrawal_hides_empty_product_and_appears_in_account_history():
    with TestClient(app) as client:
        assert client.post("/auth/demo/2").status_code == 200
        product = client.post(
            "/api/products",
            json={"name": "Nur fuer Nullbestandstest", "stock_g": 75, "cost_cents_per_100g": 80},
        ).json()
        handoff = client.post(
            "/api/handoffs",
            json={"kind": "withdrawal", "items": [{"product_id": product["id"], "grams": 75}]},
        ).json()

        assert client.post(f"/api/handoffs/{handoff['token']}/withdrawal/confirm").status_code == 200
        assert client.get("/api/products?q=Nullbestandstest").json() == []
        assert product["id"] not in {row["id"] for row in client.get("/api/bootstrap").json()["products"]}
        withdrawal = next(
            row
            for row in client.get("/api/me").json()["activity"]
            if row["type"] == "withdrawal"
            and any(item["name"] == "Nur fuer Nullbestandstest" for item in row["items"])
        )
        assert withdrawal["grams"] == 75
        assert withdrawal["amount_cents"] < 0


def test_account_history_contains_purchases_and_meals():
    with TestClient(app) as client:
        assert client.post("/auth/demo/1").status_code == 200
        activity = client.get("/api/me").json()["activity"]
        assert {row["type"] for row in activity} >= {"purchase", "meal", "balance"}
        assert any(row["items"] for row in activity if row["type"] in {"purchase", "meal"})


def test_openfoodfacts_identity_is_linked_but_nutrition_is_not_returned_as_stock_data(monkeypatch):
    async def fake_lookup(_settings, barcode):
        return {
            "barcode": barcode,
            "name": "Test Riegel",
            "brand": "Testmarke",
            "image_url": "https://example.test/bar.jpg",
            "nutrition": {"kcal_per_100g": 400, "protein_per_100g": 20, "carbs_per_100g": 50, "fat_per_100g": 10},
        }

    monkeypatch.setattr("app.main.lookup_openfoodfacts", fake_lookup)
    with TestClient(app) as client:
        product = client.post("/api/products", json={"name": "Unbekannter Riegel", "stock_g": 100, "cost_cents_per_100g": 150}).json()
        linked = client.put(f"/api/products/{product['id']}/barcode", json={"barcode": "9876543210987"})
        assert linked.status_code == 200
        assert linked.json()["product"]["brand"] == "Testmarke"
        stored_view = client.get("/api/products?barcode=9876543210987").json()[0]
        assert "kcal_per_100g" not in stored_view


def test_receipt_discount_reduces_inventory_value_but_credit_matches_paid_total():
    with TestClient(app) as client:
        assert client.post("/auth/demo/1").status_code == 200
        before_balance = client.get("/api/me").json()["balance_cents"]
        handoff = client.post("/api/handoffs", json={"kind": "receipt"}).json()
        result = client.post(
            f"/api/handoffs/{handoff['token']}/receipt/confirm",
            json={
                "lines": [
                    {
                        "name": "Rabatt-Testprodukt",
                        "quantity_g": 1000,
                        "total_cost_cents": 1000,
                    }
                ],
                "ignored_lines": [
                    {"name": "Coupon", "total_cost_cents": -200, "reason": "discount"}
                ],
                "receipt_total_cents": 800,
            },
        )

        assert result.status_code == 200
        assert result.json()["credited_cents"] == 800
        assert result.json()["inventory_cents"] == 800
        assert result.json()["balance_cents"] == before_balance + 800
        product = client.get("/api/products?q=Rabatt-Testprodukt").json()[0]
        assert product["cost_cents_per_100g"] == pytest.approx(80)


def test_deposit_is_tracked_and_cash_recipient_is_debited_on_return():
    with TestClient(app) as client:
        assert client.post("/auth/demo/1").status_code == 200
        deposit_before = client.get("/api/bootstrap").json()["deposit_balance_cents"]
        handoff = client.post("/api/handoffs", json={"kind": "receipt"}).json()
        confirmed = client.post(
            f"/api/handoffs/{handoff['token']}/receipt/confirm",
            json={
                "lines": [
                    {"name": "Pfand-Testprodukt", "quantity_g": 500, "total_cost_cents": 200}
                ],
                "ignored_lines": [
                    {"name": "PFAND", "total_cost_cents": 25, "reason": "deposit"}
                ],
                "receipt_total_cents": 225,
            },
        )
        assert confirmed.status_code == 200
        assert client.get("/api/bootstrap").json()["deposit_balance_cents"] == deposit_before + 25
        balance_before_return = client.get("/api/me").json()["balance_cents"]

        returned = client.post(
            "/api/admin/deposits/return",
            json={
                "amount_cents": 25,
                "recipient_user_id": 1,
                "note": "Testpfand bar an Alex",
            },
        )

        assert returned.status_code == 200
        assert returned.json()["deposit_balance_cents"] == deposit_before
        assert returned.json()["recipient_balance_cents"] == balance_before_return - 25


def test_handoff_cancel_really_invalidates_qr_code():
    with TestClient(app) as client:
        handoff = client.post("/api/handoffs", json={"kind": "receipt"}).json()
        cancelled = client.post(f"/api/handoffs/{handoff['token']}/cancel")

        assert cancelled.status_code == 200
        assert client.get(f"/api/handoffs/{handoff['token']}").json()["status"] == "cancelled"
        assert client.post("/auth/demo/1").status_code == 200
        invalid = client.post(
            f"/api/handoffs/{handoff['token']}/receipt/confirm",
            json={"lines": [{"name": "Zu spaet", "quantity_g": 1, "total_cost_cents": 1}]},
        )
        assert invalid.status_code == 409


def test_cancelled_cooking_restores_ingredients_and_allows_new_session():
    with TestClient(app) as client:
        product = client.get("/api/products?q=Tomaten").json()[0]
        created = client.post(
            "/api/sessions",
            json={
                "recipe_id": "demo-tomato-pasta",
                "vessels": [{"plan_key": "pan", "name": "Testpfanne", "kind": "pan", "tare_g": 100}],
            },
        ).json()
        duplicate = client.post(
            "/api/sessions",
            json={
                "recipe_id": "demo-tomato-pasta",
                "vessels": [{"plan_key": "pan", "name": "Zweite Pfanne", "kind": "pan", "tare_g": 100}],
            },
        )
        assert duplicate.status_code == 409
        vessel = created["vessels"][0]
        assert client.post(
            f"/api/sessions/{created['id']}/ingredients",
            json={"product_id": product["id"], "vessel_id": vessel["id"], "grams": 120},
        ).status_code == 200
        assert client.get("/api/products?q=Tomaten").json()[0]["stock_g"] == pytest.approx(
            product["stock_g"] - 120
        )

        cancelled = client.post(f"/api/sessions/{created['id']}/cancel")

        assert cancelled.status_code == 200
        assert cancelled.json()["restored_grams"] == 120
        assert client.get("/api/products?q=Tomaten").json()[0]["stock_g"] == pytest.approx(
            product["stock_g"]
        )


def test_financial_correction_creates_single_auditable_counter_entry():
    with TestClient(app) as client:
        assert client.post("/auth/demo/1").status_code == 200
        users = client.get("/api/admin/users").json()
        sam = next(user for user in users if user["name"] == "Sam")
        adjusted = client.post(
            "/api/admin/balance-adjustments",
            json={"user_id": sam["id"], "amount_cents": 500, "reason": "Testeinzahlung"},
        )
        assert adjusted.status_code == 200
        correction = client.post(
            "/api/admin/ledger-corrections",
            json={"entry_id": adjusted.json()["entry_id"], "reason": "Testbuchung stornieren"},
        )

        assert correction.status_code == 200
        assert correction.json()["balance_cents"] == sam["balance_cents"]
        assert client.post(
            "/api/admin/ledger-corrections",
            json={"entry_id": adjusted.json()["entry_id"], "reason": "Noch einmal"},
        ).status_code == 409


def test_finishing_cooking_requires_and_stores_remaining_food():
    with TestClient(app) as client:
        product = client.get("/api/products?q=Tomaten").json()[0]
        created = client.post(
            "/api/sessions",
            json={
                "recipe_id": "demo-tomato-pasta",
                "vessels": [{"plan_key": "pan", "name": "Restepfanne", "kind": "pan", "tare_g": 100}],
            },
        ).json()
        vessel = created["vessels"][0]
        assert client.post(
            f"/api/sessions/{created['id']}/ingredients",
            json={"product_id": product["id"], "vessel_id": vessel["id"], "grams": 100},
        ).status_code == 200
        assert client.post(
            f"/api/vessels/{vessel['id']}/finalize", json={"gross_weight_g": 180}
        ).status_code == 200
        missing_choice = client.post(
            f"/api/sessions/{created['id']}/complete", json={"note": "Noch offen"}
        )
        assert missing_choice.status_code == 409

        completed = client.post(
            f"/api/sessions/{created['id']}/complete",
            json={"disposition": "store", "note": "Als Restessen eingelagert"},
        )

        assert completed.status_code == 200
        leftovers = client.get("/api/products?q=Restepfanne").json()
        assert leftovers
        assert leftovers[0]["stock_g"] == pytest.approx(80)
