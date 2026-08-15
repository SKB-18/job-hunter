"""Lumen's HTTP surface: routes exist, validate input, and stay non-blocking.

The FastAPI app is loaded from Lumen/api/server.py by path, so these tests
exercise the same module uvicorn serves.
"""
from __future__ import annotations

import importlib.util
import time

import pytest
from fastapi.testclient import TestClient

from lumen_bridge import config as cfg

SERVER = cfg.LUMEN_DIR / "api" / "server.py"


@pytest.fixture(scope="module")
def client():
    spec = importlib.util.spec_from_file_location("lumen_server", SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return TestClient(module.app)


# â”€â”€ routing â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
@pytest.mark.parametrize("route", [
    "/api/resumes/generate",
    "/api/resumes/revise",
    "/api/resumes/task/{task_id}",
    "/api/resumes/generated",
    "/api/resumes/detail/{slug}",
    "/api/resumes/pdf/{slug}",
    "/api/resumes/review-packet/{slug}",
    "/api/resumes/rules-status",
    "/api/resumes/workspace",
    "/api/resumes/similar",
    "/api/categories",
    "/api/categories/preview",
])
def test_route_is_registered(client, route):
    paths = {r.path for r in client.app.routes if hasattr(r, "path")}
    assert route in paths


# ── categories ──────────────────────────────────────────────────────
def test_categories_returns_catalog_and_selection(client):
    body = client.get("/api/categories").json()
    assert body["catalog"], "the taxonomy should be non-empty"
    for cat in body["catalog"]:
        assert cat["subcategories"]
    assert "resolved" in body


def test_category_preview_expands_a_category_to_subcategories(client):
    body = client.get("/api/categories/preview?job_categories=data").json()
    assert body["resolved"]["subcategory_count"] > 1
    assert body["search_keywords"] and body["title_keywords"]


def test_category_preview_narrows_to_a_subcategory(client):
    body = client.get(
        "/api/categories/preview?job_categories=data&job_subcategories=data_engineering"
    ).json()
    assert body["resolved"]["subcategory_count"] == 1


def test_category_preview_does_not_persist(client):
    before = client.get("/api/categories").json()["selected_categories"]
    client.get("/api/categories/preview?job_categories=security")
    assert client.get("/api/categories").json()["selected_categories"] == before


@pytest.fixture
def config_restored():
    """Snapshot config.yaml byte-for-byte and put it back afterwards.

    These tests write real config, so they must not leave the user's file
    reformatted or missing a comment.
    """
    path = cfg.LUMEN_DIR / "config.yaml"
    before = path.read_text(encoding="utf-8")
    yield path, before
    path.write_text(before, encoding="utf-8")


def test_saving_categories_round_trips(client, config_restored):
    res = client.put("/api/categories", json={
        "job_categories": ["security"], "job_subcategories": [],
        "extra_title_keywords": [],
    })
    assert res.status_code == 200
    assert res.json()["resolved"]["selected_categories"] == ["security"]
    assert client.get("/api/categories").json()["selected_categories"] == ["security"]


def test_saving_config_preserves_its_comments(client, config_restored):
    """A plain yaml.dump would wipe the docs explaining every setting."""
    path, before = config_restored
    assert before.count("#") > 10, "config.yaml should carry explanatory comments"

    client.put("/api/categories", json={
        "job_categories": ["security"], "job_subcategories": [],
        "extra_title_keywords": [],
    })

    after = path.read_text(encoding="utf-8")
    assert "Available categories" in after
    assert "job_categories.yaml" in after
    assert "Resume generation is handled by" in after
    # Only comments bound to a key whose value actually changed may be lost.
    assert after.count("#") >= before.count("#") - 2


def test_saving_config_does_not_reorder_unrelated_keys(client, config_restored):
    path, before = config_restored
    client.put("/api/categories", json={
        "job_categories": ["security"], "job_subcategories": [],
        "extra_title_keywords": [],
    })
    after = path.read_text(encoding="utf-8")
    for key in ("azure_openai:", "ai_ranking:", "filters:", "greenhouse_companies:"):
        assert key in after
    assert after.index("azure_openai:") < after.index("greenhouse_companies:")


# ── workspace resumes ───────────────────────────────────────────────
def test_workspace_resumes_are_listed(client):
    body = client.get("/api/resumes/workspace?limit=10").json()
    assert isinstance(body, list) and body
    assert {"slug", "label", "path", "projects"} <= set(body[0])


def test_similar_resumes_are_ranked(client):
    body = client.post("/api/resumes/similar", json={
        "title": "ML Platform Engineer", "company": "Acme",
        "description": "GPU model serving, PyTorch, Triton, distributed systems, Kubernetes.",
        "top_n": 3,
    }).json()
    assert len(body) <= 3
    scores = [r["score"] for r in body]
    assert scores == sorted(scores, reverse=True)


# â”€â”€ rules status â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
def test_rules_status_reports_the_workspace_paths(client):
    body = client.get("/api/resumes/rules-status").json()
    assert body["yaml_output_dir"] == str(cfg.RESUMES_DIR)
    assert body["pdf_output_dir"] == str(cfg.PDF_DIR)
    assert body["soundness_checker"] is True
    assert body["project_sorter"] is True
    assert body["project_pool"] is True
    assert body["match_floor"] == cfg.MATCH_FLOOR


def test_rules_status_reports_readiness_as_a_bool(client):
    assert isinstance(client.get("/api/resumes/rules-status").json()["ready"], bool)


# â”€â”€ input validation â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
def test_generate_rejects_an_empty_description(client):
    r = client.post("/api/resumes/generate", json={
        "title": "SWE", "company": "Acme", "location": "", "url": "", "description": "   "})
    assert r.status_code == 400
    assert "empty" in r.json()["detail"].lower()


def test_generate_rejects_a_malformed_body(client):
    assert client.post("/api/resumes/generate", json={"title": "SWE"}).status_code == 422


def test_revise_rejects_an_empty_assessment(client):
    r = client.post("/api/resumes/revise", json={"slug": "Whatever", "assessment": "  "})
    assert r.status_code == 400


def test_revise_rejects_an_unknown_slug(client):
    r = client.post("/api/resumes/revise",
                    json={"slug": "PyTest_NeverBuilt", "assessment": "- tighten the summary"})
    assert r.status_code == 404


# â”€â”€ lookups â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
def test_generated_list_returns_an_array(client):
    assert isinstance(client.get("/api/resumes/generated").json(), list)


def test_detail_404s_for_an_unknown_slug(client):
    assert client.get("/api/resumes/detail/PyTest_NeverBuilt").status_code == 404


def test_review_packet_404s_for_an_unknown_slug(client):
    assert client.get("/api/resumes/review-packet/PyTest_NeverBuilt").status_code == 404


def test_pdf_404s_for_an_unknown_slug(client):
    assert client.get("/api/resumes/pdf/PyTest_NeverBuilt").status_code == 404


def test_unknown_task_id_404s(client):
    assert client.get("/api/resumes/task/deadbeef").status_code == 404


# â”€â”€ background task plumbing â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
def _job(company: str) -> dict:
    """Each test uses its own company so slugs never collide across tests."""
    return {"title": "SWE", "company": company, "location": "",
            "url": "", "description": "Build things with Python and Go."}


def _await(client, task_id: str, tries: int = 80) -> dict:
    for _ in range(tries):
        task = client.get(f"/api/resumes/task/{task_id}").json()
        if task["state"] != "running":
            return task
        time.sleep(0.1)
    raise AssertionError(f"task {task_id} never finished")


def test_generate_returns_a_task_id_without_blocking(client, monkeypatch):
    """A build takes minutes; the request must return immediately."""
    import lumen_bridge.generate as bridge_generate

    def slow_build(job, log=print, base=None):
        log("started")
        time.sleep(0.4)
        return {"slug": "PyTest_Async", "outstanding": [], "yaml": "cv: {}", "match_score": 95.0}

    monkeypatch.setattr(bridge_generate, "generate_resume", slow_build)

    started = time.time()
    r = client.post("/api/resumes/generate", json=_job("PyTestAsyncCo"))
    elapsed = time.time() - started

    assert r.status_code == 200
    assert elapsed < 0.3, "the endpoint blocked instead of backgrounding the build"
    task_id = r.json()["task_id"]
    assert r.json()["state"] == "running"

    task = _await(client, task_id)
    assert task["state"] == "done"
    assert task["result"]["slug"] == "PyTest_Async"
    assert "started" in task["log"]


def test_task_result_omits_the_yaml_body(client, monkeypatch):
    """The YAML is on disk; keeping it out of the payload keeps responses small."""
    import lumen_bridge.generate as bridge_generate
    monkeypatch.setattr(bridge_generate, "generate_resume",
                        lambda job, log=print, base=None: {"slug": "PyTest_Async", "outstanding": [],
                                                "yaml": "cv: {}" * 5000})

    task_id = client.post("/api/resumes/generate",
                          json=_job("PyTestYamlCo")).json()["task_id"]
    assert "yaml" not in _await(client, task_id)["result"]


def test_a_second_build_of_the_same_slug_attaches_to_the_first(client, monkeypatch):
    """Re-submitting a posting mid-build reconnects instead of being refused.

    Concurrent builds share YAML/PDF paths and must never both run - that part
    is unchanged. What changed is the ANSWER given to the second request. It
    used to be a 409 naming a task id, which is accurate and useless: the way
    people hit this is by navigating away from a running build and pasting the
    same posting into a cleared form, and at that moment an error about a task
    id is the opposite of what they need. The build they want already exists, so
    the second request is handed its id and watches it.
    """
    import lumen_bridge.generate as bridge_generate

    def slow(job, log=print, base=None):
        time.sleep(1.5)
        return {"slug": "x", "outstanding": []}

    monkeypatch.setattr(bridge_generate, "generate_resume", slow)
    body = _job("PyTestConflictCo")

    first = client.post("/api/resumes/generate", json=body)
    second = client.post("/api/resumes/generate", json=body)

    assert first.status_code == 200
    assert second.status_code == 200
    # Same task, not a second build racing the first for the same two files.
    assert second.json()["task_id"] == first.json()["task_id"]
    assert second.json()["already_running"] is True

    _await(client, first.json()["task_id"])          # leave nothing in flight


def test_a_different_slug_builds_concurrently(client, monkeypatch):
    import lumen_bridge.generate as bridge_generate

    def slow(job, log=print, base=None):
        time.sleep(0.3)
        return {"slug": "x", "outstanding": []}

    monkeypatch.setattr(bridge_generate, "generate_resume", slow)

    a = client.post("/api/resumes/generate", json=_job("PyTestAlphaCo"))
    b = client.post("/api/resumes/generate", json=_job("PyTestBetaCo"))

    assert a.status_code == 200 and b.status_code == 200
    assert a.json()["slug"] != b.json()["slug"]

    _await(client, a.json()["task_id"])
    _await(client, b.json()["task_id"])


def test_a_failing_build_reports_as_failed_not_as_a_500(client, monkeypatch):
    import lumen_bridge.generate as bridge_generate

    def boom(job, log=print, base=None):
        raise RuntimeError("azure exploded")

    monkeypatch.setattr(bridge_generate, "generate_resume", boom)

    r = client.post("/api/resumes/generate", json=_job("PyTestBoomCo"))
    assert r.status_code == 200

    task = _await(client, r.json()["task_id"])
    assert task["state"] == "failed"
    assert "azure exploded" in task["error"]
    assert "traceback" in task["result"]


def test_a_finished_task_no_longer_blocks_a_rebuild(client, monkeypatch):
    """The conflict guard must clear once the build ends, not latch forever."""
    import lumen_bridge.generate as bridge_generate
    monkeypatch.setattr(bridge_generate, "generate_resume",
                        lambda job, log=print, base=None: {"slug": "x", "outstanding": []})

    body = _job("PyTestRebuildCo")
    first = client.post("/api/resumes/generate", json=body)
    _await(client, first.json()["task_id"])

    assert client.post("/api/resumes/generate", json=body).status_code == 200


def test_finished_tasks_are_reaped(client, monkeypatch):
    """The registry must not grow without bound over a long session."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("lumen_server_reap", SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    for i in range(module.MAX_FINISHED_TASKS + 15):
        task_id = module._new_task("generate", f"slug{i}")
        module._finish_task(task_id, result={})

    module._new_task("generate", "trigger-reap")
    finished = [t for t in module._tasks.values() if t["state"] != "running"]
    assert len(finished) <= module.MAX_FINISHED_TASKS


def test_reaper_never_drops_a_running_task():
    import importlib.util
    spec = importlib.util.spec_from_file_location("lumen_server_reap2", SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    live = module._new_task("generate", "still-going")
    for i in range(module.MAX_FINISHED_TASKS + 15):
        module._finish_task(module._new_task("generate", f"done{i}"), result={})

    assert live in module._tasks
    assert module._running_task_for("still-going") == live


# â”€â”€ resume listing points at the workspace â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
def test_resume_list_reads_the_workspace_output_folder(client):
    names = client.get("/api/resumes/list").json()
    assert isinstance(names, list)
    on_disk = {p.name for p in cfg.PDF_DIR.glob("*.pdf")}
    assert set(names) <= on_disk



# ── saving keys must not destroy the .env that documents them ────────
def _fresh_server(name: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_saving_keys_preserves_env_comments_and_untouched_keys(tmp_path):
    """The .env explains which key is needed for what; a save must keep it."""
    module = _fresh_server("lumen_server_keys")
    env = tmp_path / ".env"
    env.write_text(
        "# Required for resume generation\n"
        "AZURE_OPENAI_API_KEY=old-azure\n"
        "\n"
        "# Only for job scraping\n"
        "APIFY_TOKEN=keep-me\n",
        encoding="utf-8",
    )
    module.ENV_PATH = env
    client = TestClient(module.app)

    assert client.put("/api/keys", json={"AZURE_OPENAI_API_KEY": "new-azure"}).status_code == 200

    text = env.read_text(encoding="utf-8")
    assert "# Required for resume generation" in text
    assert "# Only for job scraping" in text
    assert "AZURE_OPENAI_API_KEY=new-azure" in text
    assert "APIFY_TOKEN=keep-me" in text          # an unrelated key survives
    assert "old-azure" not in text


def test_saving_a_new_key_appends_it(tmp_path):
    module = _fresh_server("lumen_server_keys2")
    env = tmp_path / ".env"
    env.write_text("# header\nAZURE_OPENAI_API_KEY=a\n", encoding="utf-8")
    module.ENV_PATH = env
    client = TestClient(module.app)

    client.put("/api/keys", json={"ADZUNA_APP_ID": "12345"})

    text = env.read_text(encoding="utf-8")
    assert "ADZUNA_APP_ID=12345" in text
    assert "AZURE_OPENAI_API_KEY=a" in text
    assert text.startswith("# header")


def test_a_blank_key_never_clears_an_existing_one(tmp_path):
    """Leaving a field empty in the UI means 'no change', not 'delete'."""
    module = _fresh_server("lumen_server_keys3")
    env = tmp_path / ".env"
    env.write_text("AZURE_OPENAI_API_KEY=keep-this\n", encoding="utf-8")
    module.ENV_PATH = env
    client = TestClient(module.app)

    client.put("/api/keys", json={"AZURE_OPENAI_API_KEY": "", "APIFY_TOKEN": "  "})

    text = env.read_text(encoding="utf-8")
    assert "AZURE_OPENAI_API_KEY=keep-this" in text
    assert "APIFY_TOKEN" not in text          # whitespace is not a key


def test_the_settings_pages_own_field_names_actually_save(tmp_path):
    """Regression: the UI sends lowercase names the model did not declare.

    Every save returned 200 with nothing written, so the Settings page reported
    success while discarding the key you had just typed in.
    """
    import shutil
    module = _fresh_server("lumen_server_uikeys")
    env = tmp_path / ".env"
    env.write_text("# Required\nAZURE_OPENAI_API_KEY=\n", encoding="utf-8")
    config = tmp_path / "config.yaml"
    shutil.copy(cfg.LUMEN_CONFIG, config)
    module.ENV_PATH, module.CONFIG_PATH = env, config
    client = TestClient(module.app)

    # Exactly the payload Lumen/frontend/app/settings/page.tsx builds.
    body = client.put("/api/keys", json={
        "azure_endpoint": "https://real.openai.azure.com/",
        "azure_deployment": "gpt-4o-real",
        "azure_api_key": "SECRET-123",
        "apify_token": "apify-abc",
    }).json()

    assert "AZURE_OPENAI_API_KEY=SECRET-123" in env.read_text(encoding="utf-8")
    assert "APIFY_TOKEN=apify-abc" in env.read_text(encoding="utf-8")
    assert set(body["saved"]) >= {"AZURE_OPENAI_API_KEY", "APIFY_TOKEN"}


def test_endpoint_and_deployment_go_to_config_not_env(tmp_path):
    """They are configuration, not secrets - and .env would not be read for them."""
    import shutil
    import yaml as _yaml
    module = _fresh_server("lumen_server_uikeys2")
    env = tmp_path / ".env"
    env.write_text("AZURE_OPENAI_API_KEY=\n", encoding="utf-8")
    config = tmp_path / "config.yaml"
    shutil.copy(cfg.LUMEN_CONFIG, config)
    module.ENV_PATH, module.CONFIG_PATH = env, config
    client = TestClient(module.app)

    client.put("/api/keys", json={
        "azure_endpoint": "https://real.openai.azure.com/",     # trailing slash
        "azure_deployment": "gpt-4o-real",
    })

    azure = _yaml.safe_load(config.read_text(encoding="utf-8"))["azure_openai"]
    assert azure["endpoint"] == "https://real.openai.azure.com"   # slash stripped
    assert azure["deployment"] == "gpt-4o-real"
    assert azure["api_version"], "api_version must survive the write"
    assert "azure_endpoint" not in env.read_text(encoding="utf-8")
    assert config.read_text(encoding="utf-8").count("#") > 20, "comments preserved"


def test_an_entirely_unrecognised_payload_is_rejected_not_swallowed(tmp_path):
    module = _fresh_server("lumen_server_uikeys3")
    env = tmp_path / ".env"
    env.write_text("AZURE_OPENAI_API_KEY=keep\n", encoding="utf-8")
    module.ENV_PATH = env
    client = TestClient(module.app)

    r = client.put("/api/keys", json={"totally_wrong_name": "x"})
    assert r.status_code == 400
    assert "AZURE_OPENAI_API_KEY" in r.json()["detail"]
    assert env.read_text(encoding="utf-8") == "AZURE_OPENAI_API_KEY=keep\n"


def test_saved_keys_are_visible_without_a_server_restart(tmp_path):
    """.env is read into the environment at import, so a save must also export."""
    import os
    module = _fresh_server("lumen_server_uikeys4")
    env = tmp_path / ".env"
    env.write_text("APIFY_TOKEN=\n", encoding="utf-8")
    module.ENV_PATH = env
    client = TestClient(module.app)
    before = os.environ.get("APIFY_TOKEN")
    try:
        client.put("/api/keys", json={"apify_token": "live-token"})
        assert os.environ["APIFY_TOKEN"] == "live-token"
        assert client.get("/api/setup/status").json()["apify_token_set"] is True
    finally:
        if before is None:
            os.environ.pop("APIFY_TOKEN", None)
        else:
            os.environ["APIFY_TOKEN"] = before


# ── setup status must agree with `doctor` ───────────────────────────
def test_base_yaml_path_points_at_the_workspace_not_lumen():
    """It pointed inside Lumen/, where the base CV has never lived."""
    module = _fresh_server("lumen_server_paths")
    assert module.YAML_PATH == cfg.BASE_CV
    assert module.YAML_PATH.exists()


def test_base_yaml_is_readable_through_the_api(client):
    body = client.get("/api/yaml").json()
    assert "cv:" in body["content"]


def test_placeholder_credentials_are_not_reported_as_configured(client, monkeypatch):
    """Truthiness counted 'YOUR_RESOURCE' as real, so the banner said ready."""
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    body = client.get("/api/setup/status").json()

    settings = cfg.azure_settings()
    assert body["azure_endpoint_configured"] is bool(settings["endpoint"])
    assert body["azure_deployment_configured"] is bool(settings["deployment"])


def test_setup_status_and_doctor_never_disagree(client):
    """One source of truth: whatever `doctor` gates on, the banner reports."""
    body = client.get("/api/setup/status").json()
    settings = cfg.azure_settings()
    assert body["azure_key_set"] is bool(settings["api_key"])
    assert body["yaml_exists"] is cfg.BASE_CV.exists()


def test_saving_a_nested_value_keeps_the_comments_around_it(tmp_path):
    """Replacing a whole nested block dropped the comments on its inner lines."""
    module = _fresh_server("lumen_server_nested")
    config = tmp_path / "config.yaml"
    config.write_text(
        "# top doc\n"
        "azure_openai:\n"
        "  api_version: 2025-03-01-preview\n"
        "  # Fill both in, then put AZURE_OPENAI_API_KEY in Lumen/.env\n"
        "  deployment: YOUR_DEPLOYMENT_NAME\n"
        "  endpoint: https://YOUR_RESOURCE.openai.azure.com\n",
        encoding="utf-8",
    )
    module.CONFIG_PATH = config

    cfg = module.load_config()
    cfg["azure_openai"]["deployment"] = "gpt-4o-real"
    module.save_config(cfg)

    after = config.read_text(encoding="utf-8")
    assert "deployment: gpt-4o-real" in after
    assert "AZURE_OPENAI_API_KEY in Lumen/.env" in after, "inner comment lost"
    assert "# top doc" in after
    assert "api_version: 2025-03-01-preview" in after


def test_the_non_azure_openai_key_is_no_longer_accepted(tmp_path):
    """Setting it would divert the legacy scripts off the working Azure deployment."""
    module = _fresh_server("lumen_server_noopenai")
    env = tmp_path / ".env"
    env.write_text("AZURE_OPENAI_API_KEY=keep\n", encoding="utf-8")
    module.ENV_PATH = env
    client = TestClient(module.app)

    assert "OPENAI_API_KEY" not in module.ENV_KEYS
    assert "openai_key" not in module.ENV_KEY_ALIASES

    r = client.put("/api/keys", json={"openai_key": "sk-should-be-ignored"})
    assert r.status_code == 400, "an OpenAI-only payload has nothing to save"
    assert "sk-should-be-ignored" not in env.read_text(encoding="utf-8")


def test_azure_key_still_saves_alongside_the_removal(tmp_path):
    module = _fresh_server("lumen_server_noopenai2")
    env = tmp_path / ".env"
    env.write_text("AZURE_OPENAI_API_KEY=\nAPIFY_TOKEN=\n", encoding="utf-8")
    module.ENV_PATH = env
    client = TestClient(module.app)

    body = client.put("/api/keys", json={
        "azure_api_key": "azure-real", "apify_token": "apify-real",
    }).json()
    text = env.read_text(encoding="utf-8")
    assert "AZURE_OPENAI_API_KEY=azure-real" in text
    assert "APIFY_TOKEN=apify-real" in text
    assert set(body["saved"]) == {"AZURE_OPENAI_API_KEY", "APIFY_TOKEN"}


# ── the jobs database must work before the first scrape ─────────────
@pytest.mark.parametrize("route", [
    "/api/jobs", "/api/stats", "/api/applied", "/api/auto-apply/status",
])
def test_db_backed_routes_work_before_any_scrape(client, route):
    """These 500'd with "unable to open database file": Lumen/db/ is never
    created, and the `jobs` table only exists after a pipeline run."""
    assert client.get(route).status_code == 200


def test_get_db_creates_its_directory(tmp_path):
    module = _fresh_server("lumen_server_db")
    module.DB_PATH = tmp_path / "nested" / "db" / "jobs.db"
    assert not module.DB_PATH.parent.exists()

    conn = module.get_db()
    try:
        assert module.DB_PATH.parent.exists()
    finally:
        conn.close()


def test_jobs_table_is_created_empty_not_missing(tmp_path):
    module = _fresh_server("lumen_server_db2")
    module.DB_PATH = tmp_path / "db" / "jobs.db"
    conn = module.get_db()
    try:
        module.ensure_jobs_table(conn)
        names = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert "jobs" in names
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    finally:
        conn.close()


def test_generated_yaml_is_downloadable(client):
    """The UI printed the YAML path as text; a browser cannot open file://."""
    paths = {r.path for r in client.app.routes if hasattr(r, "path")}
    assert "/api/resumes/yaml/{slug}" in paths


def test_yaml_download_404s_for_an_unknown_slug(client):
    assert client.get("/api/resumes/yaml/PyTest_NeverBuilt").status_code == 404
