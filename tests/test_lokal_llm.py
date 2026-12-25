"""Lokal modell: Ollama eller llama.cpp (llama-server) bak samme chat()."""
from __future__ import annotations

import pytest

from src import config as C
from src import lokal_llm


class _Svar:
    def __init__(self, data):
        self._d = data
        self.status_code = 200

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


def test_ollama_er_standard(monkeypatch):
    kall = {}

    def post(url, json=None, timeout=None):
        kall.update(url=url, kropp=json)
        return _Svar({"message": {"content": '{"a": 1}'}})

    monkeypatch.setattr(C, "LOKAL_LLM", "ollama")
    monkeypatch.setattr(lokal_llm.requests, "post", post)
    assert lokal_llm.chat("sys", "bruker") == '{"a": 1}'
    assert kall["url"].endswith("/api/chat") and kall["kropp"]["model"] == C.OLLAMA_MODELL
    assert lokal_llm.navn() == C.OLLAMA_MODELL


def test_llamacpp_bruker_openai_api_uten_tenking(monkeypatch):
    kall = {}

    def post(url, json=None, timeout=None):
        kall.update(url=url, kropp=json)
        return _Svar({"choices": [{"message": {"content": '{"b": 2}'}}]})

    monkeypatch.setattr(C, "LOKAL_LLM", "llamacpp")
    monkeypatch.setattr(lokal_llm.requests, "post", post)
    assert lokal_llm.chat("sys", "bruker", maks=300) == '{"b": 2}'
    assert kall["url"].endswith("/v1/chat/completions")
    assert kall["kropp"]["max_tokens"] == 300
    assert kall["kropp"]["response_format"] == {"type": "json_object"}
    assert kall["kropp"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert lokal_llm.navn() == C.LLAMACPP_MODELL


def test_eksplisitt_modell_tvinger_ollama(monkeypatch):
    """Modelltesten sammenligner Ollama-modeller selv om PC-en ellers bruker llama.cpp."""
    kall = {}
    monkeypatch.setattr(C, "LOKAL_LLM", "llamacpp")
    monkeypatch.setattr(lokal_llm.requests, "post",
                        lambda url, json=None, timeout=None: kall.update(url=url, m=json["model"]) or
                        _Svar({"message": {"content": "{}"}}))
    lokal_llm.chat("s", "b", modell="qwen3:14b")
    assert kall["url"].endswith("/api/chat") and kall["m"] == "qwen3:14b"


@pytest.mark.parametrize("feil,nede", [
    (ConnectionError("HTTPConnectionPool(host='127.0.0.1', port=8089): refused"), True),
    (ConnectionError("HTTPConnectionPool(host='localhost', port=11434): refused"), True),
    (ConnectionError("mfn.se: refused"), False),
    (ValueError("8089"), False),
])
def test_er_nede_kjenner_begge_portene(feil, nede):
    assert lokal_llm.er_nede(feil) is nede


def test_fabrikkpausen_fjernes_bare_naar_den_er_var(tmp_path, monkeypatch):
    p = tmp_path / "PAUSE"
    monkeypatch.setattr(C, "FABRIKK_PAUSE", str(p))
    lokal_llm._pause_fabrikk()
    assert p.read_text(encoding="utf-8") == lokal_llm.PAUSE_MERKE
    lokal_llm._slutt_pause()
    assert not p.exists()
    p.write_text("", encoding="utf-8")  # speideren eller Kim har lagt sin egen pause
    lokal_llm._slutt_pause()
    assert p.exists()


def test_lokal_env_fyller_bare_tomme_variabler(tmp_path, monkeypatch):
    f = tmp_path / "lokal.env"
    f.write_text("# kommentar\nLOKAL_LLM=llamacpp\nOLLAMA_MODELL = qwen3:14b\nugyldig\n", encoding="utf-8")
    monkeypatch.delenv("LOKAL_LLM", raising=False)
    monkeypatch.setenv("OLLAMA_MODELL", "satt-fra-før")
    C._les_lokal_env(f)
    import os
    assert os.environ["LOKAL_LLM"] == "llamacpp"
    assert os.environ["OLLAMA_MODELL"] == "satt-fra-før"
    monkeypatch.delenv("LOKAL_LLM", raising=False)
