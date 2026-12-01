"""
Tests for restocking API endpoints and the demand forecast cost fields they rely on.
"""
from datetime import datetime, timedelta

import pytest

import main


@pytest.fixture(autouse=True)
def clear_restocking_orders():
    """Reset the in-memory restocking store so each test starts empty."""
    main.restocking_orders.clear()
    yield
    main.restocking_orders.clear()


@pytest.fixture
def restock_lines():
    """Two valid restock lines with different lead times."""
    return [
        {"item_sku": "WDG-001", "item_name": "Industrial Widget Type A",
         "quantity": 10, "unit_cost": 150.0, "lead_time_days": 14},
        {"item_sku": "FLT-405", "item_name": "Oil Filter Cartridge",
         "quantity": 20, "unit_cost": 28.0, "lead_time_days": 5},
    ]


class TestDemandForecastCostFields:
    """The Restocking tab needs unit cost and lead time on every forecast."""

    def test_demand_forecasts_have_cost_fields(self, client):
        """Test that every forecast exposes unit_cost and lead_time_days."""
        response = client.get("/api/demand")
        assert response.status_code == 200

        data = response.json()
        assert len(data) > 0
        for forecast in data:
            assert isinstance(forecast["unit_cost"], (int, float))
            assert isinstance(forecast["lead_time_days"], int)
            assert forecast["unit_cost"] > 0
            assert forecast["lead_time_days"] > 0


class TestRestockingEndpoints:
    """Test suite for restocking order endpoints."""

    def test_get_restocking_orders_empty(self, client):
        """Test that no restocking orders exist before any are submitted."""
        response = client.get("/api/restocking-orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_restocking_order(self, client, restock_lines):
        """Test submitting a valid restocking order."""
        response = client.post(
            "/api/restocking-orders", json={"budget": 5000, "items": restock_lines}
        )
        assert response.status_code == 201

        order = response.json()
        assert order["status"] == "Submitted"
        assert order["order_number"].startswith("RST-")
        assert len(order["items"]) == 2
        assert order["budget"] == 5000

    def test_restocking_order_total_cost_calculation(self, client, restock_lines):
        """Test that total cost is computed server-side from the lines."""
        response = client.post(
            "/api/restocking-orders", json={"budget": 5000, "items": restock_lines}
        )
        order = response.json()

        expected_total = 10 * 150.0 + 20 * 28.0
        assert abs(order["total_cost"] - expected_total) < 0.01

    def test_restocking_order_lead_time_calculation(self, client, restock_lines):
        """Test that order lead time is the slowest line and delivery date follows."""
        response = client.post(
            "/api/restocking-orders", json={"budget": 5000, "items": restock_lines}
        )
        order = response.json()

        assert order["lead_time_days"] == 14
        submitted = datetime.fromisoformat(order["submitted_date"])
        expected = datetime.fromisoformat(order["expected_delivery"])
        assert expected - submitted == timedelta(days=14)

    def test_submitted_order_is_listed(self, client, restock_lines):
        """Test that submitted orders appear in the list, newest first."""
        first = client.post(
            "/api/restocking-orders", json={"budget": 5000, "items": restock_lines}
        ).json()
        second = client.post(
            "/api/restocking-orders", json={"budget": 5000, "items": restock_lines[:1]}
        ).json()

        response = client.get("/api/restocking-orders")
        assert response.status_code == 200

        data = response.json()
        assert [o["id"] for o in data] == [second["id"], first["id"]]
        assert first["order_number"] != second["order_number"]

    def test_restocking_order_does_not_affect_sales_orders(self, client, restock_lines):
        """Test that restock purchases are kept out of customer orders and revenue."""
        orders_before = len(client.get("/api/orders").json())
        summary_before = client.get("/api/dashboard/summary").json()

        client.post("/api/restocking-orders", json={"budget": 5000, "items": restock_lines})

        assert len(client.get("/api/orders").json()) == orders_before
        assert client.get("/api/dashboard/summary").json() == summary_before

    def test_create_restocking_order_over_budget(self, client, restock_lines):
        """Test that an order costing more than the budget is rejected."""
        response = client.post(
            "/api/restocking-orders", json={"budget": 100, "items": restock_lines}
        )
        assert response.status_code == 400
        assert "budget" in response.json()["detail"].lower()
        assert main.restocking_orders == []

    def test_create_restocking_order_no_items(self, client):
        """Test that an empty order is rejected."""
        response = client.post("/api/restocking-orders", json={"budget": 5000, "items": []})
        assert response.status_code == 400
        assert "detail" in response.json()

    @pytest.mark.parametrize("quantity", [0, -5])
    def test_create_restocking_order_non_positive_quantity(self, client, restock_lines, quantity):
        """Test that zero or negative quantities are rejected."""
        restock_lines[0]["quantity"] = quantity
        response = client.post(
            "/api/restocking-orders", json={"budget": 5000, "items": restock_lines}
        )
        assert response.status_code == 400

    def test_restocking_order_ignores_client_prices(self, client, restock_lines):
        """Test that unit cost and lead time come from forecast data, not the request."""
        restock_lines[0]["unit_cost"] = 0.01
        restock_lines[0]["lead_time_days"] = -3
        response = client.post(
            "/api/restocking-orders", json={"budget": 5000, "items": restock_lines}
        )
        assert response.status_code == 201

        order = response.json()
        widget = next(i for i in order["items"] if i["item_sku"] == "WDG-001")
        assert widget["unit_cost"] == 150.0
        assert widget["lead_time_days"] == 14
        assert abs(order["total_cost"] - (10 * 150.0 + 20 * 28.0)) < 0.01

    def test_create_restocking_order_unknown_sku(self, client, restock_lines):
        """Test that a SKU not in the demand forecast is rejected."""
        restock_lines[0]["item_sku"] = "NOPE-999"
        response = client.post(
            "/api/restocking-orders", json={"budget": 5000, "items": restock_lines}
        )
        assert response.status_code == 400
        assert "unknown" in response.json()["detail"].lower()

    def test_create_restocking_order_duplicate_sku(self, client, restock_lines):
        """Test that the same SKU cannot appear on two lines."""
        response = client.post(
            "/api/restocking-orders",
            json={"budget": 5000, "items": [restock_lines[0], restock_lines[0]]},
        )
        assert response.status_code == 400
        assert "duplicate" in response.json()["detail"].lower()

    def test_create_restocking_order_missing_fields(self, client):
        """Test that a malformed request body fails Pydantic validation."""
        response = client.post(
            "/api/restocking-orders", json={"items": [{"item_sku": "WDG-001"}]}
        )
        assert response.status_code == 422
