#!/usr/bin/env python3
"""Reference openWakeWord streaming pipeline (the oracle for the Dart detector in frontend/lib/services/voice/wake/).

    python scripts/wake_word_reference.py <melspectrogram.onnx> <embedding_model.onnx> <word.onnx> <audio.wav 16k mono>

Prints the model's score after every 80 ms chunk. The Dart `WakePipeline` must produce the same framing: 1280-sample chunks,
1760-sample mel window (480 samples of context), mel = out / 10 + 2, an embedding of the last 76 mel frames per chunk, and the
word model over the last 16 embeddings. Needs only numpy + onnxruntime.
"""

from __future__ import annotations

import sys
import wave

import numpy as np
import onnxruntime as ort

CHUNK = 1280  # 80 ms at 16 kHz
CONTEXT = 160 * 3  # samples of the previous chunk the mel window also sees
MEL_FRAMES = 76  # embedding input window
EMB_FRAMES = 16  # word-model input window


def _session(path: str) -> ort.InferenceSession:
    return ort.InferenceSession(path, providers=["CPUExecutionProvider"])


def run(mel_path: str, emb_path: str, word_path: str, pcm16: np.ndarray) -> tuple[list[float], int]:
    mel, emb, word = _session(mel_path), _session(emb_path), _session(word_path)
    mel_buf = np.zeros((MEL_FRAMES, 32), dtype=np.float32) + 0.0
    emb_buf = np.zeros((EMB_FRAMES, 96), dtype=np.float32)
    raw = np.zeros(CONTEXT, dtype=np.float32)
    scores = []
    for start in range(0, len(pcm16) - CHUNK + 1, CHUNK):
        chunk = pcm16[start : start + CHUNK].astype(np.float32)
        window = np.concatenate([raw, chunk])[None, :]
        raw = np.concatenate([raw, chunk])[-CONTEXT:]
        spec = np.asarray(mel.run(None, {"input": window})[0]).reshape(-1, 32) / 10.0 + 2.0
        mel_buf = np.concatenate([mel_buf, spec])[-MEL_FRAMES * 4 :]
        if len(mel_buf) >= MEL_FRAMES:
            e = emb.run(None, {"input_1": mel_buf[-MEL_FRAMES:].reshape(1, MEL_FRAMES, 32, 1).astype(np.float32)})[0]
            emb_buf = np.concatenate([emb_buf, np.asarray(e).reshape(1, 96)])[-EMB_FRAMES:]
        scores.append(
            float(
                np.asarray(word.run(None, {word.get_inputs()[0].name: emb_buf[None].astype(np.float32)})[0]).ravel()[0]
            )
        )
    return scores, spec.shape[0]


if __name__ == "__main__":
    mel_p, emb_p, word_p, wav_p = sys.argv[1:5]
    with wave.open(wav_p, "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    s, frames = run(mel_p, emb_p, word_p, pcm)
    print("mel frames per chunk:", frames)
    for i, v in enumerate(s):
        print(f"{i * 0.08:5.2f}s {v:.3f}")
