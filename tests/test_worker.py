from worker import run


def test_model_extracts_fields_and_bounds_input(monkeypatch):
    def fake_llama(url, *, body, timeout):
        assert url == "http://127.0.0.1:11435/v1/chat/completions"
        assert body["response_format"]["json_schema"]["schema"]["required"] == sorted(run.FIELDS)
        assert len(body["messages"][1]["content"]) < 1400
        return {"choices": [{"message": {"content": '{"title":" A Book ","year":2021,"pages":-3,"author":null}'}}]}

    monkeypatch.setattr(run, "json_request", fake_llama)
    result = run.extract_fields("http://127.0.0.1:11435", "test-qwen", {"imprint": "x" * 4000})
    assert result["title"] == "A Book"
    assert result["year"] == 2021
    assert result["pages"] is None and result["author"] is None
    assert run.extract_fields("http://127.0.0.1:11435", "test-qwen", {"front": ""}) == {
        field: None for field in run.FIELDS
    }
