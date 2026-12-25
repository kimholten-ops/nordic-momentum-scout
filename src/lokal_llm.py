"""Lokal språkmodell på PC-en: Ollama (standard) eller llama.cpp (llama-server).

All lokal tolkning går gjennom chat(). Med LOKAL_LLM=llamacpp brukes
llama-server (OpenAI-kompatibelt API), som kan kjøre Qwen4-35B-A3B på et
16 GB-kort fordi en del av modellen leses fra SSD.

llama-server tar nesten hele skjermkortet. start() setter derfor nattfabrikken
(ComfyUI) på pause og laster ut ComfyUI- og Ollama-modeller før serveren
startes, og stopp() gir kortet tilbake. Vakten stopper serveren etter
LLAMACPP_HOLD_MIN minutter uten arbeid.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

from src import config as C

PAUSE_MERKE = "momentum-lokal-llm"
_proc: subprocess.Popen | None = None
_sist_brukt = 0.0


def bruker_llamacpp() -> bool:
    return C.LOKAL_LLM == "llamacpp"


def navn() -> str:
    """Modellnavnet som skrives i jsonl-radene."""
    return C.LLAMACPP_MODELL if bruker_llamacpp() else C.OLLAMA_MODELL


def porter() -> set[str]:
    """Portene som betyr «den lokale modellen svarer ikke» i en tilkoblingsfeil."""
    p = {"11434"}
    port = urlparse(C.LLAMACPP_URL).port
    if port:
        p.add(str(port))
    return p


def er_nede(e: Exception) -> bool:
    return "Connection" in type(e).__name__ and any(p in str(e) for p in porter())


# ---------------------------------------------------------------- selve kallet
def chat(system: str, bruker: str, *, maks: int = 1200, timeout: int = 600, modell: str | None = None) -> str:
    """Ett JSON-svar fra den lokale modellen. modell=<ollama-navn> tvinger Ollama
    (brukes av modelltesten for å sammenligne Ollama-modeller)."""
    global _sist_brukt
    _sist_brukt = time.time()
    if modell or not bruker_llamacpp():
        m = modell or C.OLLAMA_MODELL
        kropp = {"model": m, "stream": False, "format": "json",
                 "options": {"temperature": 0, "num_ctx": C.OLLAMA_NUM_CTX},
                 "messages": [{"role": "system", "content": system}, {"role": "user", "content": bruker}]}
        if m.startswith(("qwen3", "qwen4", "deepseek-r1", "gpt-oss")):
            kropp["think"] = False  # «tenke høyt» gjør uthenting mye tregere uten å hjelpe
        r = requests.post(f"{C.OLLAMA_URL.rstrip('/')}/api/chat", json=kropp, timeout=timeout)
        r.raise_for_status()
        return r.json().get("message", {}).get("content", "")
    r = requests.post(
        f"{C.LLAMACPP_URL.rstrip('/')}/v1/chat/completions",
        json={"messages": [{"role": "system", "content": system}, {"role": "user", "content": bruker}],
              "temperature": 0.2, "max_tokens": maks, "response_format": {"type": "json_object"},
              "chat_template_kwargs": {"enable_thinking": False}},
        timeout=timeout,
    )
    r.raise_for_status()
    return (r.json().get("choices") or [{}])[0].get("message", {}).get("content") or ""


# ---------------------------------------------------------------- llama-server
def oppe() -> bool:
    url = f"{C.LLAMACPP_URL.rstrip('/')}/health" if bruker_llamacpp() else f"{C.OLLAMA_URL.rstrip('/')}/api/tags"
    try:
        return requests.get(url, timeout=5).status_code == 200
    except Exception:  # noqa: BLE001
        return False


def finn_llama_server() -> str | None:
    kandidater = [C.LLAMA_SERVER, shutil.which("llama-server") or "",
                  str(Path.home() / "Downloads" / "momentum-qwen4" / "llama" / "llama-server.exe"),
                  str(Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "llama-server.exe")]
    return next((k for k in kandidater if k and Path(k).exists()), None)


def _pause_fabrikk() -> None:
    p = Path(C.FABRIKK_PAUSE)
    if p.parent.exists():
        try:
            p.write_text(PAUSE_MERKE, encoding="utf-8")
        except OSError:
            pass


def _slutt_pause() -> None:
    p = Path(C.FABRIKK_PAUSE)
    try:
        if p.exists() and p.read_text(encoding="utf-8").strip() == PAUSE_MERKE:
            p.unlink()
    except OSError:
        pass


def _frigjor_gpu(vent_sek: int = 600, sov=time.sleep) -> None:
    """Venter til ComfyUI er ferdig med bildet det lager (maks vent_sek) og laster
    ut ComfyUI- og Ollama-modellene."""
    slutt = time.time() + vent_sek
    while time.time() < slutt:
        try:
            if not requests.get(f"{C.COMFY_URL}/queue", timeout=5).json().get("queue_running"):
                break
        except Exception:  # noqa: BLE001 — ComfyUI kjører ikke
            break
        sov(20)
    for url, kropp in ((f"{C.COMFY_URL}/free", {"unload_models": True, "free_memory": True}),):
        try:
            requests.post(url, json=kropp, timeout=30)
        except Exception:  # noqa: BLE001
            pass
    try:
        for m in requests.get(f"{C.OLLAMA_URL}/api/ps", timeout=5).json().get("models") or []:
            requests.post(f"{C.OLLAMA_URL}/api/generate", json={"model": m["name"], "keep_alive": 0}, timeout=60)
    except Exception:  # noqa: BLE001
        pass


def start(vent_sek: int = 3600, logg=print) -> bool:
    """Starter llama-server hvis den ikke svarer. Returnerer True når den er klar."""
    global _proc, _sist_brukt
    if not bruker_llamacpp():
        return oppe()
    if oppe():
        return True
    _pause_fabrikk()
    exe = finn_llama_server()
    if not exe:
        logg("Fant ikke llama-server. Sett LLAMA_SERVER i lokal.env (se README «Qwen4 lokalt»).")
        return False
    _frigjor_gpu()
    port = str(urlparse(C.LLAMACPP_URL).port or 8089)
    kmd = [exe, "-hf", C.LLAMACPP_HF, "--port", port, "-c", str(C.LLAMACPP_CTX), "-ngl", "99",
           "--load-mode", "mmap", "--lazy-mode", "on", "-ot", "per_layer_token_embd=CPU",
           "--reasoning", "off", "--temp", "0.7", "--top-p", "0.8", "--top-k", "20", "--min-p", "0",
           "--presence-penalty", "1.5"]
    loggfil = C.DATA_DIR / "llama-server.log"
    loggfil.parent.mkdir(parents=True, exist_ok=True)
    flagg = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    logg(f"Starter llama-server ({C.LLAMACPP_HF}). Første gang lastes modellen ned (ca. 31 GB).")
    _proc = subprocess.Popen(kmd, stdout=open(loggfil, "a", encoding="utf-8", errors="replace"),
                             stderr=subprocess.STDOUT, creationflags=flagg)
    t0 = time.time()
    while time.time() - t0 < vent_sek:
        if _proc.poll() is not None:
            logg(f"llama-server stoppet (kode {_proc.returncode}). Se {loggfil}.")
            _proc = None
            _slutt_pause()
            return False
        if oppe():
            _sist_brukt = time.time()
            logg(f"llama-server klar etter {time.time() - t0:.0f} s.")
            return True
        _pause_fabrikk()  # hold pausen fersk mens modellen lastes
        time.sleep(10)
    stopp()
    return False


def hold() -> None:
    """Kalles jevnlig mens serveren brukes: holder fabrikkpausen fersk."""
    if bruker_llamacpp() and _proc is not None:
        _pause_fabrikk()


def stopp_hvis_ledig(minutter: int | None = None, logg=print) -> bool:
    """Stopper serveren vi selv startet når den ikke er brukt på en stund."""
    minutter = C.LLAMACPP_HOLD_MIN if minutter is None else minutter
    if _proc is not None and time.time() - _sist_brukt > minutter * 60:
        logg(f"llama-server ledig i {minutter} min – stopper og gir skjermkortet tilbake til fabrikken.")
        stopp()
        return True
    return False


def stopp() -> None:
    global _proc
    if _proc is not None:
        _proc.terminate()
        try:
            _proc.wait(timeout=60)
        except Exception:  # noqa: BLE001
            _proc.kill()
        _proc = None
    _slutt_pause()
