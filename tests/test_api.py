from fastapi.testclient import TestClient

from src.app import app

client = TestClient(app)


def test_ask_contract_and_trace():
    resp = client.post("/ask", json={"question": "What criticality tier is FIN-DB-02, and which "
                                                 "wave is it currently assigned to?"})
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"answer", "intent", "citations", "confidence", "status"}
    assert body["status"] == "OK" and body["citations"] == ["asset_inventory.csv"]
    assert "Tier 1" in body["answer"] and "Wave 2" in body["answer"]
    trace = client.get(f"/traces/{resp.headers['X-Trace-Id']}").json()
    assert [s["step"] for s in trace["steps"]][:3] == ["guard_input", "route", "verify"]


def test_rejects_empty_question():
    assert client.post("/ask", json={"question": ""}).status_code == 422
