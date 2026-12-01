"""Studio local audio server: real TTS (Kokoro-82M) and real transcription with word timestamps
(faster-whisper), behind the OpenAI REST shape so Studio's generic `openai_compatible` adapter drives it.

It is a *runtime*, not part of Studio: any server with the same endpoints (Kokoro-FastAPI, speaches,
OpenAI itself) can replace it without code changes in Studio.

    STUDIO_RUNTIMES=~/studio-runtimes  ~/studio-runtimes/audio/venv/bin/python runtimes/audio_server/server.py

Endpoints
  GET  /health
  GET  /v1/models                      -> kokoro-82m (tts), whisper-small (transcription)
  GET  /v1/audio/voices                -> Kokoro voices with their language
  POST /v1/audio/speech                {model, input, voice, speed, response_format: wav, language?}
  POST /v1/audio/transcriptions        multipart: file, model, language?, response_format=verbose_json,
                                       timestamp_granularities[]=word

Binds to 127.0.0.1 only. One request at a time per model (CPU inference); models load lazily.
"""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

ROOT = Path(os.environ.get("STUDIO_RUNTIMES", Path.home() / "studio-runtimes")) / "audio" / "models"
KOKORO_DIR = Path(os.environ.get("KOKORO_DIR", ROOT / "kokoro"))
WHISPER_DIR = Path(os.environ.get("WHISPER_DIR", ROOT / "whisper-small"))
THREADS = int(os.environ.get("AUDIO_THREADS", max(1, (os.cpu_count() or 4) // 2)))

TTS_MODEL, STT_MODEL = "kokoro-82m", "whisper-small"
# Kokoro v1.0 voice-id prefix -> (BCP-47 language, Kokoro phonemizer language). Source: Kokoro VOICES.md.
KOKORO_LANG = {"a": ("en", "en-us"), "b": ("en", "en-gb"), "e": ("es", "es"), "f": ("fr", "fr-fr"),
               "h": ("hi", "hi"), "i": ("it", "it"), "j": ("ja", "ja"), "p": ("pt", "pt-br"), "z": ("zh", "cmn")}
DEFAULT_VOICE = {"en": "af_heart", "es": "ef_dora", "fr": "ff_siwis", "hi": "hf_alpha", "it": "if_sara",
                 "ja": "jf_alpha", "pt": "pf_dora", "zh": "zf_xiaobei"}

app = FastAPI(title="Studio local audio server")
_tts: Any = None
_stt: Any = None
_tts_lock, _stt_lock = threading.Lock(), threading.Lock()


def tts() -> Any:
    global _tts
    if _tts is None:
        from kokoro_onnx import Kokoro

        _tts = Kokoro(str(KOKORO_DIR / "kokoro-v1.0.onnx"), str(KOKORO_DIR / "voices-v1.0.bin"))
    return _tts


def stt() -> Any:
    global _stt
    if _stt is None:
        from faster_whisper import WhisperModel

        _stt = WhisperModel(str(WHISPER_DIR), device="cpu", compute_type="int8", cpu_threads=THREADS)
    return _stt


def voices() -> list[dict[str, str]]:
    out = []
    for v in sorted(tts().get_voices()):
        lang = KOKORO_LANG.get(v[0])
        if lang:
            out.append({"id": v, "name": v.split("_", 1)[-1].title(), "language": lang[0],
                        "gender": {"f": "female", "m": "male"}.get(v[1:2], "")})
    return out


def decode_16k(path: str) -> np.ndarray:
    """Decode any audio to 16 kHz mono float32 with the system FFmpeg (Whisper's input format)."""
    proc = subprocess.run([os.environ.get("FFMPEG_BIN", "ffmpeg"), "-nostdin", "-loglevel", "error", "-i", path,
                           "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], capture_output=True, timeout=600)
    if proc.returncode != 0:
        raise HTTPException(400, f"cannot decode audio: {proc.stderr.decode(errors='replace')[-300:]}")
    return np.frombuffer(proc.stdout, dtype=np.float32)


@app.get("/health")
def health() -> dict[str, Any]:
    missing = [str(p) for p in (KOKORO_DIR / "kokoro-v1.0.onnx", WHISPER_DIR / "model.bin") if not p.exists()]
    return {"status": "ok" if not missing else "missing_models", "missing": missing}


@app.get("/v1/models")
def models() -> dict[str, Any]:
    return {"object": "list", "data": [
        {"id": TTS_MODEL, "object": "model", "owned_by": "local", "capability": "tts",
         "languages": sorted({x[0] for x in KOKORO_LANG.values()}), "license": "Apache-2.0"},
        {"id": STT_MODEL, "object": "model", "owned_by": "local", "capability": "transcription",
         "languages": ["*"], "license": "MIT"}]}


@app.get("/v1/audio/voices")
def list_voices() -> dict[str, Any]:
    return {"voices": voices()}


class SpeechIn(BaseModel):
    model: str = TTS_MODEL
    input: str = Field(min_length=1, max_length=20000)
    voice: str | None = None
    speed: float = Field(1.0, ge=0.5, le=2.0)
    response_format: str = "wav"
    language: str | None = None


@app.post("/v1/audio/speech")
def speech(body: SpeechIn) -> Response:
    if body.model != TTS_MODEL:
        raise HTTPException(404, f"model '{body.model}' not found")
    if body.response_format != "wav":
        raise HTTPException(400, "only response_format=wav is supported")
    lang = (body.language or "").split("-")[0].lower()
    voice = body.voice or DEFAULT_VOICE.get(lang or "en")
    if voice is None:
        raise HTTPException(400, f"language '{lang}' is not supported by {TTS_MODEL}")
    known = {v["id"]: v for v in voices()}
    if voice not in known:
        raise HTTPException(400, f"voice '{voice}' not found")
    if lang and known[voice]["language"] != lang:
        raise HTTPException(400, f"voice '{voice}' speaks {known[voice]['language']}, not '{lang}'")
    with _tts_lock:
        samples, sr = tts().create(body.input, voice=voice, speed=body.speed, lang=KOKORO_LANG[voice[0]][1])
    if samples is None or len(samples) == 0:
        raise HTTPException(500, "synthesis produced no audio")
    buf = io.BytesIO()
    sf.write(buf, np.asarray(samples, dtype=np.float32), sr, format="WAV", subtype="PCM_16")
    return Response(buf.getvalue(), media_type="audio/wav", headers={"X-Voice": voice})


@app.post("/v1/audio/transcriptions")
def transcriptions(
    file: UploadFile = File(...), model: str = Form(STT_MODEL), language: str | None = Form(None),
    response_format: str = Form("verbose_json"),
    granularities: list[str] = Form(default_factory=list, alias="timestamp_granularities[]"),
) -> dict[str, Any]:
    if model != STT_MODEL:
        raise HTTPException(404, f"model '{model}' not found")
    with tempfile.NamedTemporaryFile(suffix=Path(file.filename or "a.wav").suffix) as tmp:
        tmp.write(file.file.read())
        tmp.flush()
        audio = decode_16k(tmp.name)
    with _stt_lock:
        seg_iter, info = stt().transcribe(audio, language=language or None, word_timestamps=True,
                                          vad_filter=False, beam_size=5)
        segments = list(seg_iter)
    words = [{"word": w.word.strip(), "start": round(w.start, 3), "end": round(w.end, 3),
              "probability": round(w.probability, 3)} for s in segments for w in (s.words or [])]
    return {"task": "transcribe", "language": info.language, "duration": round(info.duration, 3),
            "text": " ".join(s.text.strip() for s in segments),
            "segments": [{"id": i, "start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip()}
                         for i, s in enumerate(segments)],
            "words": words if ("word" in granularities or not granularities) else []}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("AUDIO_PORT", "8880")), log_level="info")
