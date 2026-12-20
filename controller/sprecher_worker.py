"""Hilfsprozess: Stimmmerkmale mit sherpa-onnx (Modell CAM++ aus 3D-Speaker). Aufruf über ``controller.sprecher``."""

from __future__ import annotations

import base64
import sys

import numpy as np

from .worker import dienen

RATE = 16000
FENSTER = int(1.2 * RATE)            # so viel Ton je Vergleich: kürzer wird unsicher, länger verwischt Sprecherwechsel
SCHRITT = int(0.4 * RATE)
LEISE = 0.004                        # Effektivwert, unter dem ein Fenster nur Pause ist
LERNFENSTER = 3 * RATE
EINDEUTIG = 0.2                      # so weit unter der Grenze ist auch ein angeschnittener eigener Satz auszuschließen


def main():
    import sherpa_onnx
    rechner = sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=sys.argv[1], num_threads=2))

    def vektor(ton: np.ndarray) -> np.ndarray:
        s = rechner.create_stream()
        s.accept_waveform(RATE, ton)
        s.input_finished()
        v = np.array(rechner.compute(s), dtype=np.float32)
        return v / max(float(np.linalg.norm(v)), 1e-9)

    def fenster(ton: np.ndarray, laenge: int, schritt: int) -> list[tuple[int, int]]:
        if len(ton) < laenge + schritt:
            return [(0, len(ton))]
        starts = [*range(0, len(ton) - laenge, schritt), len(ton) - laenge]
        return [(a, a + laenge) for a in starts if float(np.sqrt((ton[a:a + laenge] ** 2).mean())) >= LEISE]

    def verarbeite(daten: dict) -> dict:
        ton = np.frombuffer(base64.b64decode(daten["pcm"]), np.int16).astype(np.float32) / 32768.0
        if daten.get("anlernen"):
            teile = np.array([vektor(ton[a:e]) for a, e in fenster(ton, LERNFENSTER, LERNFENSTER // 2)])
            mitte = teile.mean(0)
            mitte /= max(float(np.linalg.norm(mitte)), 1e-9)
            return {"profil": np.round(mitte, 6).tolist(), "gleich": round(float((teile @ mitte).min()), 3), "teile": len(teile)}
        profil = np.array(daten["profil"], dtype=np.float32)

        def messen(schritt: int) -> list:
            return [[a, e, round(float(vektor(ton[a:e]) @ profil), 3)] for a, e in fenster(ton, FENSTER, schritt)]
        # Erst grob: Meist spricht nur einer. Genau nachsehen nur, wo eigene und fremde Stellen zusammenkommen könnten.
        teile, grenze = messen(FENSTER), float(daten.get("grenze") or 0)
        if len(teile) > 1 and not (all(t[2] >= grenze for t in teile) or all(t[2] < grenze - EINDEUTIG for t in teile)):
            teile = messen(SCHRITT)
        return {"teile": teile}
    dienen(verarbeite)


if __name__ == "__main__":
    main()
