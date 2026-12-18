from pydantic import SecretStr
from decimal import Decimal

from test_costs import make_case
from test_staff import worker
from test_users import client  # noqa: F401  (pytest fixture)


def item(c, **updates):
    response = c.post("/api/v1/inventory/items", json={"area": "MECHANICAL", "name": "Filtro olio", "code": " W712 ", "unit": "PZ",
                                                       "unit_cost": "6.50", "min_quantity": "4", "quantity": "10", **updates})
    assert response.status_code == 201, response.text
    return response.json()


def test_stock_in_out_count_and_value(client):
    c, _, _ = client
    filtro = item(c)
    assert filtro["code"] == "W712" and filtro["quantity"] == "10" and filtro["value"] == "65.00" and not filtro["low"]
    vernice = item(c, area="BODY", category="VERNICE", name="Base opaca nero", unit="L", unit_cost="40", quantity="0", min_quantity="1", code=None)
    assert vernice["low"]  # nothing on the shelf

    # Carico at a different price: average cost.
    moved = c.post(f"/api/v1/inventory/items/{filtro['id']}/movements", json={"kind": "IN", "quantity": "10", "unit_cost": "7.50", "supplier": "Ricambi Roma"})
    assert moved.status_code == 201, moved.text
    assert moved.json()["item"]["quantity"] == "20" and moved.json()["item"]["unit_cost"] == "7.00"

    # Scarico to a pratica keeps the pratica and the plate.
    case = make_case(c, "GH482KL", "MECHANICAL")
    out = c.post(f"/api/v1/inventory/items/{filtro['id']}/movements", json={"kind": "OUT", "quantity": "17", "repair_case_id": case["id"]})
    assert out.status_code == 201, out.text
    assert out.json()["movement"]["plate"] == "GH482KL" and out.json()["movement"]["quantity"] == "-17"
    assert out.json()["item"]["quantity"] == "3" and out.json()["item"]["low"]  # under the minimum of 4
    # Not more than what is on the shelf.
    assert c.post(f"/api/v1/inventory/items/{filtro['id']}/movements", json={"kind": "OUT", "quantity": "5"}).status_code == 409

    # Rettifica: the count says 2.
    count = c.post(f"/api/v1/inventory/items/{filtro['id']}/movements", json={"kind": "ADJUST", "quantity": "2", "note": "Inventario"})
    assert count.json()["item"]["quantity"] == "2" and count.json()["movement"]["quantity"] == "-1"

    data = c.get("/api/v1/inventory").json()
    assert data["can_manage"] and data["area"] is None
    assert data["totals"]["MECHANICAL"] == {"items": 1, "low": 1, "value": "14.00"}
    assert data["totals"]["BODY"]["low"] == 1

    history = c.get(f"/api/v1/inventory/movements?item_id={filtro['id']}").json()
    assert sorted(m["kind"] for m in history) == ["ADJUST", "IN", "IN", "OUT"]
    assert [m["note"] for m in history if m["kind"] == "IN"].count("Giacenza iniziale") == 1
    for_case = c.get(f"/api/v1/inventory/movements?repair_case_id={case['id']}").json()
    assert len(for_case) == 1 and for_case[0]["case_number"] == case["case_number"]

    # Undo the rettifica: back to 3.
    adjust = next(m for m in history if m["kind"] == "ADJUST")
    undo = c.delete(f"/api/v1/inventory/movements/{adjust['id']}")
    assert undo.status_code == 204
    assert next(i for i in c.get("/api/v1/inventory").json()["items"] if i["id"] == filtro["id"])["quantity"] == "3"

    # Editing does not touch the quantity.
    edited = c.put(f"/api/v1/inventory/items/{filtro['id']}", json={**filtro, "location": "Scaffale A2", "quantity": "999"})
    assert edited.status_code == 200 and edited.json()["location"] == "Scaffale A2" and edited.json()["quantity"] == "3"

    assert c.delete(f"/api/v1/inventory/items/{filtro['id']}").status_code == 204
    assert [i["name"] for i in c.get("/api/v1/inventory").json()["items"]] == ["Base opaca nero"]


def test_mechanic_sees_and_moves_only_meccanica(client):
    c, _, _ = client
    filtro = item(c)
    vernice = item(c, area="BODY", name="Trasparente", unit="L")
    mechanic, _, _ = worker(c, "mec@example.com", "MECHANIC")
    data = mechanic.get("/api/v1/inventory")
    assert data.status_code == 200, data.text
    assert data.json()["area"] == "MECHANICAL" and not data.json()["can_manage"]
    assert [i["name"] for i in data.json()["items"]] == ["Filtro olio"]
    assert mechanic.post(f"/api/v1/inventory/items/{filtro['id']}/movements", json={"kind": "OUT", "quantity": "1"}).status_code == 201
    assert mechanic.post(f"/api/v1/inventory/items/{vernice['id']}/movements", json={"kind": "OUT", "quantity": "1"}).status_code == 403
    assert mechanic.post("/api/v1/inventory/items", json={"area": "BODY", "name": "Stucco"}).status_code == 403
    assert mechanic.post("/api/v1/inventory/items", json={"area": "MECHANICAL", "name": "Candela"}).status_code == 201
    assert mechanic.delete(f"/api/v1/inventory/items/{filtro['id']}").status_code == 403
    make_case(c, "AB123CD", "MECHANICAL")
    make_case(c, "FT219RX", "BODY")
    assert [row["plate"] for row in mechanic.get("/api/v1/inventory/cases").json()] == ["AB123CD"]
    assert {row["plate"] for row in c.get("/api/v1/inventory/cases").json()} == {"AB123CD", "FT219RX"}


def test_invalid_articles(client):
    c, _, _ = client
    assert c.post("/api/v1/inventory/items", json={"area": "MECHANICAL", "name": "  "}).status_code == 422
    assert c.post("/api/v1/inventory/items", json={"area": "OTHER", "name": "X"}).status_code == 422
    assert c.post("/api/v1/inventory/items", json={"area": "BODY", "name": "X", "category": "NOPE"}).status_code == 422
    created = item(c, quantity="0")
    assert c.post(f"/api/v1/inventory/items/{created['id']}/movements", json={"kind": "IN", "quantity": "0"}).status_code == 422
    assert Decimal(created["value"]) == 0


def photo_b64():
    import base64, io
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (1200, 800), (200, 30, 30)).save(out, format="JPEG")
    return base64.b64encode(out.getvalue()).decode()


def test_barcode_lookup_tools_and_photo_reading(client, monkeypatch):
    c, _, _ = client
    from app.core.config import get_settings
    from app.services import stock_photo
    chiave = item(c, name="Chiave dinamometrica", category="ATTREZZO", code="1760/20", barcode="8014230 123457",
                  serial_number="BT-2231", condition="OK", quantity="1", min_quantity="0")
    assert chiave["barcode"] == "8014230123457" and chiave["serial_number"] == "BT-2231" and chiave["condition"] == "OK"
    assert c.get("/api/v1/inventory/lookup?code=8014230123457").json()["id"] == chiave["id"]
    assert c.get("/api/v1/inventory/lookup?code=1760/20").json()["id"] == chiave["id"]
    assert c.get("/api/v1/inventory/lookup?code=999").status_code == 404
    # The same barcode cannot be on two articles; a wrong condition is refused.
    assert c.post("/api/v1/inventory/items", json={"area": "BODY", "name": "Altro", "barcode": "8014230123457"}).status_code == 409
    assert c.post("/api/v1/inventory/items", json={"area": "BODY", "name": "Altro", "condition": "ROTTO"}).status_code == 422
    assert c.put(f"/api/v1/inventory/items/{chiave['id']}", json={**chiave, "condition": "DA_RIPARARE"}).json()["condition"] == "DA_RIPARARE"

    # Without the API key the photo is still kept, nothing is read.
    monkeypatch.setattr(get_settings(), "openai_api_key", None)
    plain = c.post("/api/v1/inventory/read-photo", json={"image": photo_b64()}).json()
    assert plain["values"] is None and plain["photo"].startswith("data:image/jpeg;base64,")
    assert c.post("/api/v1/inventory/read-photo", json={"image": "x" * 200}).status_code == 422

    monkeypatch.setattr(get_settings(), "openai_api_key", SecretStr("test"))
    monkeypatch.setattr(stock_photo, "read_article", lambda jpeg: {"name": "Filtro aria", "brand": "Mann", "code": "C 25 114",
                        "barcode": "4011558", "serial_number": None, "category": "RICAMBIO", "unit": "PZ"})
    read = c.post("/api/v1/inventory/read-photo", json={"image": "data:image/jpeg;base64," + photo_b64()}).json()
    assert read["values"]["code"] == "C 25 114" and read["photo"]
    saved = c.post("/api/v1/inventory/items", json={"area": "MECHANICAL", **{k: v for k, v in read["values"].items() if v}, "photo": read["photo"]})
    assert saved.status_code == 201 and saved.json()["photo"] == read["photo"]


def test_photo_recognition_returns_visual_basis_without_saving_an_article(client, monkeypatch):
    from app.core.config import get_settings
    from app.services import stock_photo
    c, _, _ = client
    monkeypatch.setattr(get_settings(), "openai_api_key", SecretStr("test-only"))
    monkeypatch.setattr(stock_photo, "read_article", lambda jpeg: {
        "name":"Lampadine", "brand":None, "code":None, "barcode":None, "serial_number":None,
        "category":"RICAMBIO", "unit":"PZ", "recognition_basis":"VISUAL"})
    response = c.post("/api/v1/inventory/read-photo", json={"image":photo_b64()})
    assert response.status_code == 200
    result = response.json()
    assert result["recognition_basis"] == "VISUAL"
    assert result["values"]["name"] == "Lampadine"
    assert result["values"]["code"] is None and result["values"]["barcode"] is None
    assert "recognition_basis" not in result["values"]
    assert c.get("/api/v1/inventory").json()["items"] == []


def test_photo_service_drops_uncertain_names_and_keeps_only_supported_fields(monkeypatch):
    import json
    import httpx
    from app.core.config import get_settings
    from app.services import stock_photo
    monkeypatch.setattr(get_settings(), "openai_api_key", SecretStr("test-only"))
    result = {"is_article":True, "recognition_basis":"UNCERTAIN", "name":"Unknown exact part", "brand":" BOSCH ", "code":None,
              "barcode":None, "serial_number":None, "category":"RICAMBIO", "unit":"PZ"}
    def post(url, **kwargs):
        request = kwargs["json"]
        assert url == "https://api.openai.com/v1/responses"
        assert request["model"] == "gpt-6-luna" and request["store"] is False
        assert request["reasoning"] == {"effort":"none"}
        assert "VISUAL" in request["input"][0]["content"][0]["text"]
        assert request["text"]["format"]["strict"] is True
        return httpx.Response(200, request=httpx.Request("POST", url), json={"status":"completed", "output":[{"type":"message","content":[{"type":"output_text","text":json.dumps(result)}]}]})
    monkeypatch.setattr(httpx, "post", post)
    values = stock_photo.read_article(b"test-image-no-network")
    assert values["name"] is None and values["brand"] == "BOSCH"
    assert values["recognition_basis"] == "UNCERTAIN"
    result.update(recognition_basis="LABEL", name="Filtro carburante", code="PUR-PF2024", barcode="5 901655 240344")
    values = stock_photo.read_article(b"test-image-no-network")
    assert values["name"] == "Filtro carburante" and values["code"] == "PUR-PF2024"
    assert values["barcode"] == "5901655240344"


def test_known_barcode_reuses_existing_photo_without_ai_or_new_stock(client, monkeypatch):
    from app.services import stock_photo
    c, _, _ = client
    saved = item(c, barcode="4047026097979", name="Pastiglie", quantity="3")
    def no_ai(*args, **kwargs):
        raise AssertionError("Known stock must not call AI")
    monkeypatch.setattr(stock_photo, "read_article", no_ai)
    response = c.post("/api/v1/inventory/read-photo", json={"image":photo_b64(), "barcode":"4047026097979"})
    assert response.status_code == 200
    result = response.json()
    assert result["existing_item"]["id"] == saved["id"]
    assert result["photo"] == (saved.get("photo") or "")
    stock = c.get("/api/v1/inventory").json()["items"]
    assert len(stock) == 1 and stock[0]["quantity"] == "3"


def test_unknown_barcode_survives_without_openai_configuration(client, monkeypatch):
    from app.core.config import get_settings
    c, _, _ = client
    monkeypatch.setattr(get_settings(), "openai_api_key", None)
    result = c.post("/api/v1/inventory/read-photo", json={"image":photo_b64(), "barcode":"5901655240344"}).json()
    assert result["values"] == {"barcode":"5901655240344"}
    assert result["photo"].startswith("data:image/jpeg;base64,") and "OpenAI" in result["message"]


def test_openai_bad_responses_do_not_produce_article_guesses(monkeypatch):
    import httpx
    import pytest
    from app.core.config import get_settings
    from app.services import stock_photo
    from app.services.libretto import LibrettoError
    monkeypatch.setattr(get_settings(), "openai_api_key", SecretStr("test-only"))
    for payload in [{"status":"incomplete"}, {"status":"completed", "output":[{"content":[{"type":"refusal"}]}]},
                    {"status":"completed", "output":[{"content":[{"type":"output_text", "text":"not json"}]}]}]:
        monkeypatch.setattr(httpx, "post", lambda *a, **k: httpx.Response(200, request=httpx.Request("POST", "https://api.openai.com/v1/responses"), json=payload))
        with pytest.raises(LibrettoError):
            stock_photo.read_article(b"test-no-network")
    monkeypatch.setattr(httpx, "post", lambda *a, **k: httpx.Response(429, request=httpx.Request("POST", "https://api.openai.com/v1/responses")))
    with pytest.raises(LibrettoError, match="Limite o credito OpenAI"):
        stock_photo.read_article(b"test-no-network")


def test_qr_url_never_overrides_product_barcode(client, monkeypatch):
    from app.services import stock_photo
    from app.core.config import get_settings
    c, _, _ = client
    monkeypatch.setattr(get_settings(), "openai_api_key", SecretStr("test-only"))
    url = "http://aam-europe.contitech.de/pic.cshtml?ID=4PK1022%20EL"
    monkeypatch.setattr(stock_photo, "read_article", lambda jpeg: {"name":"Cinghia Poly-V", "code":"4 PK 1022 ELAST", "barcode":"4010858000001"})
    result = c.post("/api/v1/inventory/read-photo", json={"image":photo_b64(), "barcode":url}).json()
    assert result["values"]["barcode"] == "4010858000001"
    monkeypatch.setattr(stock_photo, "read_article", lambda jpeg: {"name":"Cinghia Poly-V", "barcode":url})
    result = c.post("/api/v1/inventory/read-photo", json={"image":photo_b64(), "barcode":url}).json()
    assert result["values"]["barcode"] is None
    monkeypatch.setattr(get_settings(), "openai_api_key", None)
    result = c.post("/api/v1/inventory/read-photo", json={"image":photo_b64(), "barcode":url}).json()
    assert result["values"] is None
    assert stock_photo._clean("barcode", url) is None
    assert stock_photo._clean("barcode", "5 901655 240344") == "5901655240344"
