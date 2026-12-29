from test_users import client  # noqa: F401  (pytest fixture)


def test_plate_can_be_corrected(client):
    c, _, _ = client
    vehicle = c.post("/api/v1/vehicles", json={"license_plate": "AB123CD"}).json()
    other = c.post("/api/v1/vehicles", json={"license_plate": "ZZ999ZZ"}).json()

    fixed = c.patch(f"/api/v1/vehicles/{vehicle['id']}", json={"license_plate": " ab 124 cd ".replace(" ", "")})
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["license_plate"] == "AB124CD"
    assert c.get("/api/v1/vehicles/by-plate/AB123CD").status_code == 404
    assert c.get("/api/v1/vehicles/by-plate/AB124CD").status_code == 200

    # Same plate again is a no-op; a plate of another vehicle or a malformed one is refused.
    assert c.patch(f"/api/v1/vehicles/{vehicle['id']}", json={"license_plate": "AB124CD"}).status_code == 200
    assert c.patch(f"/api/v1/vehicles/{vehicle['id']}", json={"license_plate": other["license_plate"].lower()}).status_code == 409
    assert c.patch(f"/api/v1/vehicles/{vehicle['id']}", json={"license_plate": "A1"}).status_code == 422


def test_make_and_model_can_be_typed_by_hand(client):
    c, _, _ = client
    vehicle = c.post("/api/v1/vehicles", json={"license_plate": "AB123CD"}).json()
    saved = c.patch(f"/api/v1/vehicles/{vehicle['id']}", json={"make": "Fiat", "model": "Ducato"}).json()
    assert (saved["make"], saved["model"], saved["license_plate"]) == ("Fiat", "Ducato", "AB123CD")
