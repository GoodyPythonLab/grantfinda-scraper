import copy
import json

import pytest
import responses

from grantfinda_collector import ai
from grantfinda_collector.ai import API_URL, GeminiClient, validate
from grantfinda_collector.enrich import build_item
from grantfinda_collector.models import RawItem

from conftest import NOW, load_json, read_fixture

MODEL = "gemini-test"
URL = API_URL.format(model=MODEL)


def raw():
    html_text = read_fixture("legit_page.txt")
    return RawItem(id="wl-1", source="Example", source_kind="watchlist", source_url="https://examplefoundation.org/p",
                   title="Example Programme", text=html_text, official_url="https://examplefoundation.org/p",
                   hard={"funder": "Example Foundation", "official_url": "https://examplefoundation.org/p"})


def reply(obj):
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(obj) if not isinstance(obj, str) else obj}]}}]}


def good_fields():
    return json.loads(load_json("gemini_ok.json")["candidates"][0]["content"]["parts"][0]["text"])


def client(**kw):
    return GeminiClient("test-key", model=MODEL, sleep=lambda s: None, **kw)


@responses.activate
def test_valid_reply_is_used():
    responses.post(URL, json=load_json("gemini_ok.json"))
    c = client()
    out = c.extract(raw())
    assert out["deadline"] == "2027-03-01" and out["amount_max"] == 5000.0
    assert c.calls == 1
    sent = json.loads(responses.calls[0].request.body)
    prompt = sent["contents"][0]["parts"][0]["text"]
    assert "own words" in prompt and "Never guess amounts or deadlines" in prompt
    assert sent["generationConfig"]["responseMimeType"] == "application/json"
    assert responses.calls[0].request.headers["x-goog-api-key"] == "test-key"
    item = build_item(raw(), out, NOW, {"examplefoundation.org"})
    assert item["summary"].startswith("Seed funding")
    assert item["eligibility_points"][0] == "Early-stage startup or small business"


@responses.activate
def test_invalid_then_valid_retries_once():
    bad = good_fields()
    bad["opportunity_type"] = "loan"
    responses.post(URL, json=reply(bad))
    responses.post(URL, json=reply(good_fields()))
    c = client()
    out = c.extract(raw())
    assert out is not None and c.calls == 2
    retry_prompt = json.loads(responses.calls[1].request.body)["contents"][0]["parts"][0]["text"]
    assert "previous reply was rejected" in retry_prompt


@responses.activate
def test_two_invalid_replies_fall_back_to_rules():
    responses.post(URL, json=reply("not json at all"))
    responses.post(URL, json=reply("{\"title\": 5}"))
    c = client()
    assert c.extract(raw()) is None
    assert c.calls == 2
    item = build_item(raw(), None, NOW, {"examplefoundation.org"})
    assert item["deadline"] == "2027-03-01"  # rules found it
    assert item["amount_max"] == 5000


@responses.activate
def test_quota_error_disables_ai_for_rest_of_run():
    responses.post(URL, status=429, json={"error": {"code": 429}})
    c = client()
    assert c.extract(raw()) is None
    assert not c.available and "429" in c.disabled_reason
    assert c.extract(raw()) is None
    assert len(responses.calls) == 1


@responses.activate
def test_call_cap_and_throttle():
    responses.post(URL, json=load_json("gemini_ok.json"))
    sleeps = []
    t = [0.0]
    c = GeminiClient("k", model=MODEL, max_calls=2, min_interval=7, sleep=lambda s: sleeps.append(s), clock=lambda: t[0])
    c.extract(raw())
    c.extract(raw())
    assert c.extract(raw()) is None  # cap reached, no third request
    assert len(responses.calls) == 2
    assert sleeps and abs(sleeps[0] - 7) < 1e-6


def test_validation_rules():
    ok, errors = validate(good_fields())
    assert ok and not errors
    for key, value in [("deadline", "March 2027"), ("currency", "naira"), ("sectors", "health"), ("nigerians_eligible", "yes")]:
        d = good_fields()
        d[key] = value
        assert validate(d)[0] is None, key
    d = good_fields()
    d["amount_min"], d["amount_max"] = 10, 5
    assert validate(d)[0] is None
    d = good_fields()
    del d["summary"]
    assert validate(d)[0] is None
    d = good_fields()
    d["summary"] = "One. Two from the U.S. Government. Three. Four."
    assert validate(d)[0]["summary"] == "One. Two from the U.S. Government."


def test_parse_reply_strips_code_fences():
    assert ai.parse_reply('```json\n{"a": 1}\n```') == {"a": 1}


def test_no_key_means_no_client(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert GeminiClient.from_env() is None
    monkeypatch.setenv("GEMINI_API_KEY", "YOUR_GEMINI_API_KEY")
    assert GeminiClient.from_env() is None
    monkeypatch.setenv("GEMINI_API_KEY", "real")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-custom")
    c = GeminiClient.from_env(model="ignored-default")
    assert c is not None and c.model == "gemini-custom"
    monkeypatch.delenv("GEMINI_MODEL")
    assert GeminiClient.from_env(model="gemini-flash-latest").model == "gemini-flash-latest"
