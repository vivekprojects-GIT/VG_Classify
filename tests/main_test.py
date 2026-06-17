from src import main


class TestMain:
    def test_health_returns_200(self):
        event = {"requestContext": {"http": {"method": "GET", "path": "/health"}}}
        response = main.handler(event, {})
        assert response["statusCode"] == 200

    def test_turn_validation_returns_422(self):
        # Malformed body (missing required fields) → 422, no AWS needed
        # (validation happens before the store is ever built).
        event = {
            "requestContext": {"http": {"method": "POST", "path": "/turn"}},
            "body": "{}",
        }
        response = main.handler(event, {})
        assert response["statusCode"] == 422
