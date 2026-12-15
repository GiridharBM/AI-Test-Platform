"""M17-B tests: the Ollama sidecar provider and GPU detection logic.

Every runtime interaction runs against an in-process scripted fake over
loopback (stdlib ``http.server``) or against monkeypatched ``nvidia-smi``.
No model weights, no GPU, and no external network are required: nothing here
may download anything or leave the host.
"""

import importlib
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.agents import llm
from app.core import config
from app.inference import gpu
from app.inference.ollama_backend import OllamaBackend, validate_endpoint
from app.inference.registration import (
    build_configured_backend,
    maybe_register_configured_provider,
)

_ATP_LLM_VARS = (
    "ATP_LLM_ENABLED",
    "ATP_LLM_PROVIDER",
    "ATP_LLM_TIMEOUT_SECONDS",
    "ATP_LLM_ENDPOINT",
    "ATP_LLM_MODEL",
    "ATP_LLM_CONNECT_TIMEOUT_SECONDS",
    "ATP_LLM_MIN_VRAM_MB",
    "ATP_LLM_MAX_PROMPT_CHARS",
)


@pytest.fixture(autouse=True)
def _clean_registry():
    saved_backends = dict(llm._BACKENDS)
    saved_local = llm._LOCAL_BACKEND
    yield
    llm._BACKENDS.clear()
    llm._BACKENDS.update(saved_backends)
    llm._LOCAL_BACKEND = saved_local


@pytest.fixture
def llm_env(request):
    def _apply(env):
        saved = {name: os.environ.get(name) for name in _ATP_LLM_VARS}
        for name in _ATP_LLM_VARS:
            os.environ.pop(name, None)
        os.environ.update(env)

        def _restore():
            for name, old in saved.items():
                if old is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = old
            importlib.reload(config)

        request.addfinalizer(_restore)
        return importlib.reload(config)

    return _apply


class _FakeOllama:
    """Scripted loopback Ollama stand-in.

    ``script`` maps (method, path) to (status, body, delay_seconds).
    Every request body is recorded for assertion.
    """

    def __init__(self, script):
        self.script = script
        self.requests: list[tuple[str, str, bytes]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                outer.requests.append((self.command, self.path, body))
                entry = outer.script.get((self.command, self.path))
                if entry is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                status, payload, delay = entry
                if delay:
                    time.sleep(delay)
                raw = payload.encode() if isinstance(payload, str) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self._handle()

            def do_POST(self):
                self._handle()

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def last_json(self, path="/api/generate"):
        for method, seen_path, body in reversed(self.requests):
            if method == "POST" and seen_path == path:
                return json.loads(body.decode())
        raise AssertionError(f"no POST {path} recorded")


@pytest.fixture
def stopped_runtime():
    """A fake whose port is closed: connection-refused behaviour."""
    fake = _FakeOllama({})
    url = fake.url
    fake.stop()
    return url


def _tags(*names):
    return {"models": [{"name": n} for n in names]}


def _spec_dict():
    return {
        "target_qualified_name": "calc.add",
        "target_file": "calc.py",
        "target_type": "function",
        "priority": 2,
        "test_type": "unit",
        "suggested_test_name": "test_add_basic",
        "risk_score": 0.5,
    }


# ── Configuration ───────────────────────────────────────────────────────

class TestSidecarConfig:
    def test_defaults(self, llm_env):
        mod = llm_env({})
        assert mod.LLM_ENDPOINT == "http://127.0.0.1:11434"
        assert mod.LLM_MODEL == "qwen2.5-coder:7b"
        assert mod.LLM_CONNECT_TIMEOUT_SECONDS == 5
        assert mod.LLM_MIN_VRAM_MB == 4096
        assert mod.LLM_MAX_PROMPT_CHARS == 12000

    def test_overrides(self, llm_env):
        mod = llm_env({
            "ATP_LLM_ENDPOINT": "http://localhost:11434",
            "ATP_LLM_MODEL": "qwen2.5-coder:7b",
            "ATP_LLM_CONNECT_TIMEOUT_SECONDS": "2",
            "ATP_LLM_MIN_VRAM_MB": "0",
            "ATP_LLM_MAX_PROMPT_CHARS": "4000",
        })
        assert mod.LLM_ENDPOINT == "http://localhost:11434"
        assert mod.LLM_CONNECT_TIMEOUT_SECONDS == 2
        assert mod.LLM_MIN_VRAM_MB == 0
        assert mod.LLM_MAX_PROMPT_CHARS == 4000

    @pytest.mark.parametrize("var,bad", [
        ("ATP_LLM_CONNECT_TIMEOUT_SECONDS", "0"),
        ("ATP_LLM_CONNECT_TIMEOUT_SECONDS", "abc"),
        ("ATP_LLM_MIN_VRAM_MB", "-1"),
        ("ATP_LLM_MAX_PROMPT_CHARS", "10"),
        ("ATP_LLM_MAX_PROMPT_CHARS", "abc"),
    ])
    def test_bounds_rejected(self, var, bad, llm_env):
        with pytest.raises(ValueError):
            llm_env({var: bad})

    @pytest.mark.parametrize("var", ["ATP_LLM_ENDPOINT", "ATP_LLM_MODEL"])
    def test_empty_rejected(self, var, llm_env):
        with pytest.raises(ValueError):
            llm_env({var: ""})


# ── Loopback-only transport ─────────────────────────────────────────────

class TestLoopbackOnly:
    @pytest.mark.parametrize("raw,expected", [
        ("http://127.0.0.1:11434", "http://127.0.0.1:11434"),
        ("http://127.0.0.1:11434/", "http://127.0.0.1:11434"),
        ("http://localhost:1234", "http://localhost:1234"),
        ("http://127.0.0.1", "http://127.0.0.1:11434"),
        ("http://[::1]:11434", "http://::1:11434"),
        ("http://LOCALHOST:11434", "http://localhost:11434"),
    ])
    def test_allowed(self, raw, expected):
        assert validate_endpoint(raw) == expected

    @pytest.mark.parametrize("raw", [
        "http://192.168.1.10:11434",
        "http://10.0.0.5:11434",
        "http://example.com:11434",
        "https://127.0.0.1:11434",
        "http://user:pass@127.0.0.1:11434",
        "http://127.0.0.1:11434@evil.example/",
        "ftp://127.0.0.1:11434",
        "",
        "   ",
        "not-a-url",
        "http:///no-host",
        None,
        1234,
    ])
    def test_rejected(self, raw):
        with pytest.raises(ValueError):
            validate_endpoint(raw)

    def test_backend_construction_enforces_loopback(self):
        with pytest.raises(ValueError):
            OllamaBackend(endpoint="http://192.168.1.10:11434")
        with pytest.raises(ValueError):
            OllamaBackend(endpoint="http://127.0.0.1:11434", model="  ")
        with pytest.raises(ValueError):
            OllamaBackend(endpoint="http://127.0.0.1:11434", model="m", timeout=0)


# ── Runtime state: health and model presence ────────────────────────────

class TestRuntimeState:
    def test_health_serving(self):
        fake = _FakeOllama({("GET", "/api/tags"): (200, _tags("b", "a"), 0)})
        try:
            backend = OllamaBackend(endpoint=fake.url, model="a")
            state = backend.health()
            assert state["serving"] is True
            assert state["models"] == ["a", "b"]
            assert state["error"] is None
            assert state["endpoint"] == fake.url
        finally:
            fake.stop()

    def test_health_stopped_is_false_not_raise(self, stopped_runtime):
        backend = OllamaBackend(endpoint=stopped_runtime, model="m")
        state = backend.health()
        assert state["serving"] is False
        assert state["models"] == []
        assert state["error"]

    def test_health_http_error_is_false(self):
        fake = _FakeOllama({("GET", "/api/tags"): (500, {"error": "x"}, 0)})
        try:
            assert OllamaBackend(endpoint=fake.url, model="m").health()["serving"] is False
        finally:
            fake.stop()

    def test_health_malformed_body_is_false(self):
        fake = _FakeOllama({("GET", "/api/tags"): (200, "not-json{{{", 0)})
        try:
            assert OllamaBackend(endpoint=fake.url, model="m").health()["serving"] is False
        finally:
            fake.stop()

    def test_ensure_model_present(self):
        fake = _FakeOllama({("GET", "/api/tags"): (200, _tags("m"), 0)})
        try:
            assert OllamaBackend(endpoint=fake.url, model="m").ensure_model() == "m"
        finally:
            fake.stop()

    def test_ensure_model_missing_names_pull(self):
        fake = _FakeOllama({("GET", "/api/tags"): (200, _tags("other"), 0)})
        try:
            with pytest.raises(RuntimeError, match="ollama pull"):
                OllamaBackend(endpoint=fake.url, model="m").ensure_model()
        finally:
            fake.stop()

    def test_ensure_model_stopped_names_serve(self, stopped_runtime):
        with pytest.raises(RuntimeError, match="ollama serve"):
            OllamaBackend(endpoint=stopped_runtime, model="m").ensure_model()


# ── Protocol compatibility through the M17-A registry ───────────────────

def _register(url, model="m", **kwargs):
    backend = OllamaBackend(endpoint=url, model=model, **kwargs)
    llm.register_backend("test-ollama", backend)
    return backend


class TestProtocolCompatibility:
    def test_backend_satisfies_registry_contract(self):
        fake = _FakeOllama({})
        try:
            backend = OllamaBackend(endpoint=fake.url, model="m")
            assert llm.register_backend("test-ollama", backend) == "test-ollama"
        finally:
            fake.stop()

    def test_analyze_end_to_end(self, monkeypatch):
        body = {"response": json.dumps({"description": "off-by-one in add", "confidence": 0.8})}
        fake = _FakeOllama({("POST", "/api/generate"): (200, body, 0)})
        try:
            _register(fake.url)
            monkeypatch.setattr(config, "DIAGNOSIS_AI_ENABLED", True)
            monkeypatch.setattr(config, "LLM_PROVIDER", "test-ollama")
            bug = llm.analyze({"project_id": "p"})
            assert bug.description == "off-by-one in add"
            assert bug.model == "m"
            sent = fake.last_json()
            assert sent["model"] == "m"
            assert sent["stream"] is False
            assert sent["options"]["temperature"] == 0
        finally:
            fake.stop()

    def test_suggest_tests_end_to_end(self, monkeypatch):
        body = {"response": json.dumps([_spec_dict()])}
        fake = _FakeOllama({("POST", "/api/generate"): (200, body, 0)})
        try:
            _register(fake.url)
            monkeypatch.setattr(config, "LLM_ENABLED", True)
            monkeypatch.setattr(config, "LLM_PROVIDER", "test-ollama")
            specs = llm.suggest_tests({"project_id": "p"})
            assert len(specs) == 1
            assert specs[0].suggested_test_name == "test_add_basic"
        finally:
            fake.stop()

    def test_suggest_fix_end_to_end(self, monkeypatch):
        suggestion = {"file_path": "calc.py", "before": "a - b", "after": "a + b"}
        body = {"response": json.dumps([suggestion])}
        fake = _FakeOllama({("POST", "/api/generate"): (200, body, 0)})
        try:
            _register(fake.url)
            monkeypatch.setattr(config, "LLM_ENABLED", True)
            monkeypatch.setattr(config, "LLM_PROVIDER", "test-ollama")
            out = llm.suggest_fix({"project_id": "p"}, [{"finding_id": "f1"}])
            assert out == [suggestion]
        finally:
            fake.stop()

    def test_prompt_is_bounded(self, monkeypatch):
        body = {"response": json.dumps({"description": "d"})}
        fake = _FakeOllama({("POST", "/api/generate"): (200, body, 0)})
        try:
            _register(fake.url, max_prompt_chars=200)
            monkeypatch.setattr(config, "DIAGNOSIS_AI_ENABLED", True)
            monkeypatch.setattr(config, "LLM_PROVIDER", "test-ollama")
            llm.analyze({"project_id": "p", "blob": "x" * 5000})
            sent = fake.last_json()
            assert "[truncated" in sent["prompt"]
            assert len(sent["prompt"]) < 5000
        finally:
            fake.stop()


# ── Failure handling: transport, malformed, timeout ─────────────────────

class TestFailures:
    def test_http_error_raises(self, monkeypatch):
        fake = _FakeOllama({("POST", "/api/generate"): (500, {"error": "boom"}, 0)})
        try:
            _register(fake.url)
            monkeypatch.setattr(config, "LLM_ENABLED", True)
            monkeypatch.setattr(config, "LLM_PROVIDER", "test-ollama")
            with pytest.raises(RuntimeError):
                llm.suggest_tests({"project_id": "p"})
        finally:
            fake.stop()

    def test_truncated_generation_rejected(self, monkeypatch):
        body = {"response": "[{\"target_qualified_name\": \"x\"", "done_reason": "length"}
        fake = _FakeOllama({("POST", "/api/generate"): (200, body, 0)})
        try:
            _register(fake.url)
            monkeypatch.setattr(config, "LLM_ENABLED", True)
            monkeypatch.setattr(config, "LLM_PROVIDER", "test-ollama")
            with pytest.raises(ValueError, match="truncated"):
                llm.suggest_tests({"project_id": "p"})
        finally:
            fake.stop()

    @pytest.mark.parametrize("response", [
        "just some prose, no json",
        '{"response_key_missing": true}',
        '[{"target_qualified_name": "x"}]',
        "",
    ])
    def test_malformed_output_raises_value_error(self, response, monkeypatch):
        fake = _FakeOllama({("POST", "/api/generate"): (200, {"response": response}, 0)})
        try:
            _register(fake.url)
            monkeypatch.setattr(config, "LLM_ENABLED", True)
            monkeypatch.setattr(config, "LLM_PROVIDER", "test-ollama")
            with pytest.raises(ValueError):
                llm.suggest_tests({"project_id": "p"})
        finally:
            fake.stop()

    def test_generation_without_response_key_raises(self):
        fake = _FakeOllama({("POST", "/api/generate"): (200, {"done": True}, 0)})
        try:
            backend = OllamaBackend(endpoint=fake.url, model="m")
            with pytest.raises(ValueError, match="response"):
                backend.analyze({"project_id": "p"})
        finally:
            fake.stop()

    def test_slow_runtime_times_out(self, monkeypatch):
        fake = _FakeOllama({("POST", "/api/generate"): (200, {"response": "[]"}, 4)})
        try:
            _register(fake.url, timeout=1, connect_timeout=1)
            monkeypatch.setattr(config, "LLM_ENABLED", True)
            monkeypatch.setattr(config, "LLM_PROVIDER", "test-ollama")
            with pytest.raises(TimeoutError):
                llm.suggest_tests({"project_id": "p"})
        finally:
            fake.stop()

    def test_stopped_runtime_raises_fast_for_fallback(self, monkeypatch, stopped_runtime):
        backend = OllamaBackend(endpoint=stopped_runtime, model="m")
        llm.register_backend("test-ollama", backend)
        monkeypatch.setattr(config, "DIAGNOSIS_AI_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "test-ollama")
        with pytest.raises(RuntimeError):
            llm.analyze({"project_id": "p"})


# ── Lifecycle and registration ──────────────────────────────────────────

class TestLifecycle:
    def test_close_is_idempotent(self):
        fake = _FakeOllama({})
        try:
            backend = OllamaBackend(endpoint=fake.url, model="m")
            backend.close()
            backend.close()
            with pytest.raises(RuntimeError, match="closed"):
                backend.analyze({"project_id": "p"})
        finally:
            fake.stop()

    def test_maybe_register_noop_when_disabled(self, monkeypatch):
        monkeypatch.setattr(config, "LLM_ENABLED", False)
        assert maybe_register_configured_provider() is None
        assert llm.registered_providers() == []

    def test_maybe_register_unknown_provider_warns_only(self, monkeypatch):
        monkeypatch.setattr(config, "LLM_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "wat")
        assert maybe_register_configured_provider() is None
        assert llm.registered_providers() == []

    def test_maybe_register_ollama(self, monkeypatch):
        monkeypatch.setattr(config, "LLM_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "ollama")
        assert maybe_register_configured_provider() == "ollama"
        assert llm.get_backend("ollama") is not None
        # Idempotent: second call reuses the registration.
        assert maybe_register_configured_provider() == "ollama"

    def test_build_unknown_provider_raises(self, monkeypatch):
        monkeypatch.setattr(config, "LLM_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "wat")
        with pytest.raises(RuntimeError):
            build_configured_backend()

    def test_build_disabled_returns_none(self, monkeypatch):
        monkeypatch.setattr(config, "LLM_ENABLED", False)
        assert build_configured_backend() is None


# ── GPU detection and VRAM gating (fully mocked) ─────────────────────────

_SMI_OK = "NVIDIA GeForce RTX 5060 Laptop GPU, 591.97, 8151, 7899\r\n"


def _smi_result(stdout="", returncode=0, stderr=""):
    class _Proc:
        pass

    proc = _Proc()
    proc.returncode = returncode
    proc.stdout = stdout.encode()
    proc.stderr = stderr.encode()
    return proc


class TestGpuDetection:
    def test_parse_windows_csv(self):
        gpus = gpu.parse_smi_csv(_SMI_OK)
        assert len(gpus) == 1
        assert gpus[0]["total_mb"] == 8151
        assert gpus[0]["free_mb"] == 7899
        assert "5060" in gpus[0]["name"]

    def test_parse_skips_header_blanks_and_bad_rows(self):
        text = (
            "name, driver_version, memory.total [MiB], memory.free [MiB]\r\n"
            "\r\n"
            "GPU-A, 1.0, 8000, 1000\n"
            "GPU-B, 1.0, broken, 2000\n"
            "GPU-C, 1.0, 8000, 7000\n"
        )
        gpus = gpu.parse_smi_csv(text)
        assert [g["name"] for g in gpus] == ["GPU-A", "GPU-C"]

    def test_info_success_picks_roomiest_gpu(self, monkeypatch):
        monkeypatch.setattr(gpu.shutil, "which", lambda _: "nvidia-smi")
        monkeypatch.setattr(
            gpu.subprocess, "run",
            lambda *a, **k: _smi_result("GPU-A, 1.0, 8000, 1000\nGPU-B, 1.0, 8000, 7000\n"),
        )
        info = gpu.gpu_info()
        assert info["available"] is True
        assert info["count"] == 2
        assert info["primary"]["name"] == "GPU-B"
        assert info["error"] is None

    def test_info_no_binary(self, monkeypatch):
        monkeypatch.setattr(gpu.shutil, "which", lambda _: None)
        info = gpu.gpu_info()
        assert info["available"] is False
        assert info["primary"] is None

    def test_info_timeout(self, monkeypatch):
        import subprocess as _sp

        monkeypatch.setattr(gpu.shutil, "which", lambda _: "nvidia-smi")

        def _raise(*a, **k):
            raise _sp.TimeoutExpired("nvidia-smi", 10)

        monkeypatch.setattr(gpu.subprocess, "run", _raise)
        assert gpu.gpu_info()["available"] is False

    def test_info_nonzero_exit(self, monkeypatch):
        monkeypatch.setattr(gpu.shutil, "which", lambda _: "nvidia-smi")
        monkeypatch.setattr(
            gpu.subprocess, "run", lambda *a, **k: _smi_result("", 1, "nope")
        )
        info = gpu.gpu_info()
        assert info["available"] is False
        assert "nope" in info["error"]

    def test_info_unparsable_output(self, monkeypatch):
        monkeypatch.setattr(gpu.shutil, "which", lambda _: "nvidia-smi")
        monkeypatch.setattr(
            gpu.subprocess, "run", lambda *a, **k: _smi_result("garbage\n")
        )
        assert gpu.gpu_info()["available"] is False

    def test_vram_gate(self):
        info = {
            "available": True,
            "primary": {"name": "G", "free_mb": 7899, "total_mb": 8151},
        }
        assert gpu.check_vram(4096, info)["ok"] is True
        assert gpu.check_vram(0, info)["ok"] is True
        failed = gpu.check_vram(8000, info)
        assert failed["ok"] is False
        assert "7899" in failed["message"]
        missing = gpu.check_vram(4096, {"available": False, "error": "x"})
        assert missing["ok"] is False
