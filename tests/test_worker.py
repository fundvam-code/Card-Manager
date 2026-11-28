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


def test_ollama_enforces_metadata_schema_and_selects_a_verbatim_excerpt(monkeypatch):
    from worker import descriptions

    def fake(url, *, body, timeout):
        assert url == "http://127.0.0.1:11434/api/chat"
        assert body["stream"] is False
        if "index" in body["format"]["properties"]:
            return {"message": {"content": '{"index":1,"description":"not found in reference"}'}}
        return {"message": {"content": '{"title":" Example ","description":"unsupported claim"}'}}

    monkeypatch.setattr(run, "json_request", fake)
    fields = run.extract_fields("http://127.0.0.1:11434", "qwen3-vl:2b", {"contents": "Contents"}, backend="ollama")
    assert fields["title"] == "Example" and "description" not in fields
    reference = {
        "text": "This paragraph concerns the history of book illustration. The second excerpt concerns the printing techniques of the period.",
        "source": {"source": "Open Library", "url": "https://openlibrary.org/works/OL42W"},
    }
    result = run.source_description("http://127.0.0.1:11434", "qwen3-vl:2b", "ollama", reference)
    assert result["description"] == "The second excerpt concerns the printing techniques of the period."
    assert result["description_source"] == reference["source"]
    assert run.source_description("", "", "ollama", None)["description"] is None
    assert len(descriptions.select_excerpt(["word " * 40], 99).split()) == 25


def test_search_only_saves_concrete_same_edition_prices_and_annotation():
    from worker.pricing import extract_references

    data = """
    <yandexsearch><response>
      <doc><url>https://www.labirint.ru/books/42/?track=1</url><title>Путеводитель по горам</title>
        <passages><passage>ISBN 978-0-306-40615-7. Цена 1 250 руб.</passage>
        <passage>Аннотация: Издание посвящено маршрутам по горам и содержит карты для самостоятельных путешествий.</passage></passages></doc>
      <doc><url>https://foreign.example/books/9</url><title>Путеводитель по горам</title>
        <passages><passage>ISBN 9780306406157. Цена 200 ₽.</passage></passages></doc>
      <doc><url>https://www.labirint.ru/books/8/</url><title>Другая книга</title>
        <passages><passage>ISBN 9780306406157. Цена 100 ₽.</passage></passages></doc>
      <doc><url>https://www.labirint.ru/books/9/</url><title>Путеводитель по горам</title>
        <passages><passage>ISBN 9780306406157. Цена от 500 ₽.</passage></passages></doc>
    </response></yandexsearch>
    """
    fields = {"title": "Путеводитель по горам", "isbn": "9780306406157"}
    offers, reference = extract_references(data, fields, "labirint.ru", "Лабиринт", "new")
    assert offers == [{"price_rub": 1250, "url": "https://www.labirint.ru/books/42/", "source": "Лабиринт", "condition": "new"}]
    assert reference["text"].startswith("Издание посвящено")
    assert reference["source"]["url"] == offers[0]["url"]


def test_open_library_fallback_is_bound_to_the_recognized_book(monkeypatch):
    from worker import descriptions

    monkeypatch.setattr(descriptions.time, "sleep", lambda _: None)
    calls = []

    def library(url, *, timeout):
        calls.append(url)
        if "/isbn/" in url:
            return {"title": "Горные маршруты", "key": "/books/OL42M", "works": [{"key": "/works/OL777W"}]}
        return {"description": {"value": "Путеводитель описывает горные маршруты с картами и замечаниями для путешественников."}}

    reference = descriptions.library_description(library, {"isbn": "9780306406157", "title": "Горные маршруты"})
    assert reference["source"]["url"] == "https://openlibrary.org/works/OL777W"
    assert len(calls) == 2
    assert descriptions.library_description(library, {"isbn": "9780306406157", "title": "Другая книга"}) is None
    assert len(calls) == 3
