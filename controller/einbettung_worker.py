"""Text-Einbettungen ohne LLM (Hilfsprozess, siehe ``worker.py``) – multilingual-e5-small, int8-ONNX.

    python -m controller.einbettung_worker <modellverzeichnis>

Anfrage ``{"texte": [...], "art": "query" | "passage"}`` → ``{"vektoren": [[384 Werte, L2-normiert], …],
"dauer_ms"}``. E5 erwartet die Vorsilbe „query: “ für Suchanfragen und „passage: “ für gespeicherte Texte;
der Satzvektor ist der Mittelwert der Token-Vektoren (ohne Auffüllung).
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np

from .worker import dienen

MAX_TOKENS = 256          # Erinnerungen sind kurz; längere Texte werden abgeschnitten
STAPEL = 16


class Einbetter:
    def __init__(self, verzeichnis: Path):
        import onnxruntime
        from tokenizers import Tokenizer
        optionen = onnxruntime.SessionOptions()
        optionen.intra_op_num_threads = 2            # der Controller und die Skripte brauchen auch Rechenzeit
        optionen.inter_op_num_threads = 1
        self.sitzung = onnxruntime.InferenceSession(str(verzeichnis / "model_quantized.onnx"), optionen,
                                                    providers=["CPUExecutionProvider"])
        self.eingaben = {e.name for e in self.sitzung.get_inputs()}
        self.tokenizer = Tokenizer.from_file(str(verzeichnis / "tokenizer.json"))
        self.tokenizer.enable_truncation(MAX_TOKENS)
        self.tokenizer.enable_padding()

    def vektoren(self, texte: list[str], art: str) -> np.ndarray:
        vorsilbe = "query: " if art == "query" else "passage: "
        out = []
        for i in range(0, len(texte), STAPEL):
            kodiert = self.tokenizer.encode_batch([vorsilbe + str(t) for t in texte[i:i + STAPEL]])
            ids = np.array([k.ids for k in kodiert], dtype=np.int64)
            maske = np.array([k.attention_mask for k in kodiert], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": maske}
            if "token_type_ids" in self.eingaben:
                feed["token_type_ids"] = np.zeros_like(ids)
            versteckt = self.sitzung.run(None, feed)[0]                       # (n, tokens, 384)
            m = maske[..., None].astype(np.float32)
            mittel = (versteckt * m).sum(1) / np.clip(m.sum(1), 1e-9, None)
            out.append(mittel / np.clip(np.linalg.norm(mittel, axis=1, keepdims=True), 1e-9, None))
        return np.concatenate(out) if out else np.zeros((0, 384), dtype=np.float32)


def main():
    einbetter = Einbetter(Path(sys.argv[1]))

    def verarbeite(daten: dict) -> dict:
        start = time.monotonic()
        texte = [str(t) for t in daten.get("texte") or []]
        v = einbetter.vektoren(texte, str(daten.get("art") or "passage"))
        return {"vektoren": np.round(v, 5).tolist(), "dauer_ms": int((time.monotonic() - start) * 1000)}
    dienen(verarbeite)


if __name__ == "__main__":
    main()
