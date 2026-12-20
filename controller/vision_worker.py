"""Bildanalyse ohne LLM (Hilfsprozess, siehe ``worker.py``): Personen, Gesichter, Gesichtsmerkmale.

    python -m controller.vision_worker <modellverzeichnis>

Anfrage ``{"jpeg_base64": …, "personen": true, "gesichter": true}`` →
``{"breite", "hoehe", "personen": [{box, konfidenz}], "gesichter": [{box, konfidenz, groesse, schaerfe,
merkmale (128 Werte, L2-normiert), bild_base64 (ausgerichtetes Gesicht 112×112, JPEG)}], "dauer_ms"}``.

Gleiche Person: Kosinus-Ähnlichkeit der Merkmale ≥ 0,363 (Empfehlung von OpenCV für SFace).
"""

from __future__ import annotations

import base64
import sys
import time
from pathlib import Path

import cv2
import numpy as np

from .worker import dienen

YOLO_GROESSE = 640
PERSON_SCHWELLE = 0.45
GESICHT_SCHWELLE = 0.8
THREADS = 2                     # mehr verkürzt kaum, kostet auf vielen Kernen aber doppelt so viel Rechenzeit


class Analyse:
    def __init__(self, verzeichnis: Path):
        cv2.setNumThreads(THREADS)
        self.finder = cv2.FaceDetectorYN.create(str(verzeichnis / "face_detection_yunet_2023mar.onnx"), "",
                                                (320, 320), GESICHT_SCHWELLE, 0.3, 50)
        self.merkmale = cv2.FaceRecognizerSF.create(str(verzeichnis / "face_recognition_sface_2021dec.onnx"), "")
        self.yolo = cv2.dnn.readNetFromONNX(str(verzeichnis / "object_detection_yolox_2022nov.onnx"))
        gitter, schritte = [], []
        for schritt in (8, 16, 32):
            n = YOLO_GROESSE // schritt
            xv, yv = np.meshgrid(np.arange(n), np.arange(n))
            gitter.append(np.stack((xv, yv), 2).reshape(-1, 2))
            schritte.append(np.full((n * n, 1), schritt))
        self.gitter = np.concatenate(gitter).astype(np.float32)
        self.schritte = np.concatenate(schritte).astype(np.float32)

    def personen(self, bild) -> list[dict]:
        """YOLOX-S (COCO), nur Klasse 0 = Person."""
        h, w = bild.shape[:2]
        faktor = min(YOLO_GROESSE / h, YOLO_GROESSE / w)
        gepolstert = np.full((YOLO_GROESSE, YOLO_GROESSE, 3), 114, np.uint8)
        gepolstert[:int(h * faktor), :int(w * faktor)] = cv2.resize(bild, (int(w * faktor), int(h * faktor)))
        self.yolo.setInput(np.transpose(gepolstert.astype(np.float32), (2, 0, 1))[np.newaxis])
        roh = self.yolo.forward()[0]
        return personen_aus_yolox(roh, self.gitter, self.schritte, faktor, w, h)

    def gesichter(self, bild) -> list[dict]:
        h, w = bild.shape[:2]
        self.finder.setInputSize((w, h))
        _, funde = self.finder.detect(bild)
        out = []
        for f in funde if funde is not None else []:
            ausgerichtet = self.merkmale.alignCrop(bild, f)
            m = self.merkmale.feature(ausgerichtet).flatten()
            m = m / (np.linalg.norm(m) or 1.0)
            x, y, bw, bh = (int(round(v)) for v in f[:4])
            grau = cv2.cvtColor(ausgerichtet, cv2.COLOR_BGR2GRAY)
            ok, jpg = cv2.imencode(".jpg", ausgerichtet, [cv2.IMWRITE_JPEG_QUALITY, 85])
            out.append({"box": [x, y, bw, bh], "konfidenz": round(float(f[-1]), 3), "groesse": int(min(bw, bh)),
                        "schaerfe": round(float(cv2.Laplacian(grau, cv2.CV_64F).var()), 1),
                        "merkmale": [round(float(v), 5) for v in m],
                        "bild_base64": base64.b64encode(jpg.tobytes()).decode() if ok else ""})
        return out

    def __call__(self, anfrage: dict) -> dict:
        start = time.monotonic()
        roh = np.frombuffer(base64.b64decode(anfrage["jpeg_base64"]), np.uint8)
        bild = cv2.imdecode(roh, cv2.IMREAD_COLOR)
        if bild is None:
            raise ValueError("Bild nicht lesbar")
        h, w = bild.shape[:2]
        out = {"breite": w, "hoehe": h,
               "personen": self.personen(bild) if anfrage.get("personen", True) else [],
               "gesichter": self.gesichter(bild) if anfrage.get("gesichter", True) else []}
        out["dauer_ms"] = int((time.monotonic() - start) * 1000)
        return out


def personen_aus_yolox(roh, gitter, schritte, faktor: float, w: int, h: int) -> list[dict]:
    roh = roh.copy()
    roh[:, :2] = (roh[:, :2] + gitter) * schritte
    roh[:, 2:4] = np.exp(roh[:, 2:4]) * schritte
    werte = roh[:, 4] * roh[:, 5]                      # Objekt × Klasse „Person“
    auswahl = werte >= PERSON_SCHWELLE
    if not auswahl.any():
        return []
    b, werte = roh[auswahl, :4] / faktor, werte[auswahl]
    boxen = [[float(cx - bw / 2), float(cy - bh / 2), float(bw), float(bh)] for cx, cy, bw, bh in b]
    behalten = cv2.dnn.NMSBoxes(boxen, werte.tolist(), PERSON_SCHWELLE, 0.45)
    out = []
    for i in np.array(behalten).flatten():
        x, y, bw, bh = boxen[int(i)]
        x0, y0 = max(0, int(x)), max(0, int(y))
        out.append({"box": [x0, y0, int(min(w, x + bw)) - x0, int(min(h, y + bh)) - y0],
                    "konfidenz": round(float(werte[int(i)]), 3)})
    return sorted(out, key=lambda p: -p["konfidenz"])


if __name__ == "__main__":
    dienen(Analyse(Path(sys.argv[1])))
