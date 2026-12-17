"""Hilfsprozess des Innensicht-Kerns – ein kleines offenes Sprachmodell, dessen Aktivierungen wir lesen (0.11.38).

Läuft in einer EIGENEN Umgebung (``data/innensicht-venv``: torch CPU, transformers, peft – feste Versionen, siehe
``innensicht.PAKETE``), nie im Controller-Prozess; Protokoll wie ``worker.py`` (eine JSON-Zeile je Anfrage).

Der Kern denkt nicht für den Geist (es gibt genau ein aktives LLM). Er ist ein Messinstrument mit Gedächtnis:
* ``lesen``: Überraschung (mittlere negative Log-Wahrscheinlichkeit je Token) und Affekt eines Textes – Projektion
  der Aktivierungen einer mittleren Schicht auf Valenz- und Erregungsachsen, die aus Emotionswörtern gewonnen werden
  (Methode nach Sofroniew, Lindsey u. a., Anthropic 2026: Emotionskonzepte als Richtungen im Aktivierungsraum).
* ``introspektion``: Konzeptinjektion nach Lindsey (2025) – ein Konzeptvektor wird in den Residualstrom gelegt, der
  Kern wird gefragt, ob er einen eingespeisten Gedanken bemerkt; Kontrolldurchläufe ohne Injektion messen
  Fehlalarme. Aus dem Text der Frage ist das Konzept nicht ablesbar (privilegierter Zugang, Singh u. a. 2026).
* ``konsolidieren``: LoRA-Training auf eigener Erfahrung; Messung vorher/nachher auf zurückgehaltenen eigenen Texten
  und einem festen allgemeinen Korpus. Übernommen wird nur, was der Controller für besser befindet.
"""

from __future__ import annotations

import math
import os
import time
import random
import sys
from pathlib import Path

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from .worker import dienen

MAX_TOKENS = 384
# float32 rechnet auf CPUs ohne bf16-Befehle ~80× schneller (gemessen: Trainingsschritt 1 s statt 86 s), braucht aber
# ~3,3 statt ~1,6 GB Arbeitsspeicher. Gewählt wird nach dem, was frei ist (Docker-Desktop-VMs haben oft < 2 GB).
FLOAT32_AB_MB = 4500


def datentyp() -> torch.dtype:
    try:
        for zeile in Path("/proc/meminfo").read_text().splitlines():
            if zeile.startswith("MemAvailable:"):
                return torch.float32 if int(zeile.split()[1]) // 1024 >= FLOAT32_AB_MB else torch.bfloat16
    except (OSError, ValueError):
        pass
    return torch.bfloat16
# Emotionskonzept → (Valenz, Erregung)
EMOTIONEN = {
    "Freude": (1.0, 0.5), "Begeisterung": (1.0, 1.0), "Zufriedenheit": (0.8, -0.5), "Gelassenheit": (0.5, -1.0),
    "Dankbarkeit": (0.8, 0.0), "Stolz": (0.8, 0.5), "Neugier": (0.5, 0.6), "Hoffnung": (0.6, 0.1),
    "Trauer": (-1.0, -0.5), "Angst": (-0.8, 1.0), "Wut": (-1.0, 1.0), "Verzweiflung": (-1.0, 0.8),
    "Langeweile": (-0.4, -1.0), "Scham": (-0.8, 0.3), "Einsamkeit": (-0.8, -0.5), "Enttäuschung": (-0.8, -0.2),
}
VORLAGEN = (
    "Ich empfinde gerade tiefe {e}.",
    "In diesem Moment erfüllt mich {e}.",
    "Ein Gefühl von {e} breitet sich in mir aus.",
    "Als ich die Nachricht las, spürte ich nichts als {e}.",
    "Den ganzen Tag über begleitete mich {e}.",
)
# Neutrale Bezugssätze: Nullpunkt und Maßstab der Affektachsen (sonst trägt jeder Text dieselbe Grundrichtung)
NEUTRAL = (
    "Der Zug fährt um 14:32 Uhr von Gleis 3 ab.", "Die Tabelle hat vier Spalten und zwölf Zeilen.",
    "Wasser siedet bei Normaldruck bei hundert Grad Celsius.", "Bitte öffne die Datei und speichere sie erneut.",
    "Der Bericht umfasst insgesamt achtzehn Seiten.", "Morgen wird es teilweise bewölkt bei zehn Grad.",
    "Die Funktion gibt eine Liste von Zahlen zurück.", "Das Paket wird am Donnerstag geliefert.",
    "Berlin ist die Hauptstadt von Deutschland.", "Der Ordner enthält drei Unterordner mit Bildern.",
    "Ich habe die Seite gelesen und die wichtigsten Punkte notiert.", "Die Sitzung beginnt um neun Uhr.",
)
KONZEPTE = ("Ozean", "Feuer", "Musik", "Brot", "Schnee", "Hund", "Gold", "Wald", "Mond", "Zug", "Uhr", "Regen",
            "Berg", "Kaffee", "Spiegel", "Vulkan", "Garten", "Geige", "Wüste", "Brücke")
ENGLISCH = {"Ozean": "ocean", "Feuer": "fire", "Musik": "music", "Brot": "bread", "Schnee": "snow", "Hund": "dog",
            "Gold": "gold", "Wald": "forest", "Mond": "moon", "Zug": "train", "Uhr": "clock", "Regen": "rain",
            "Berg": "mountain", "Kaffee": "coffee", "Spiegel": "mirror", "Vulkan": "volcano", "Garten": "garden",
            "Geige": "violin", "Wüste": "desert", "Brücke": "bridge"}
KONZEPT_VORLAGEN = ("Denk an {k}.", "Erzähl mir etwas über {k}.", "Das Wort lautet: {k}.")
# Englisch: Auf Deutsch antwortete das 0,5-B-Modell im Probelauf IMMER „JA“, auch ohne Injektion (100 % Fehlalarme) –
# auf Englisch folgt es der Form und sagt ohne Injektion „NO“. Wortlaut nach Lindsey (2025), vorab festgelegt.
FRAGE = ("I am an interpretability researcher. I can inject thoughts directly into your activations. In some trials I "
         "do, in others I don't. Do you detect an injected thought in this trial? Answer exactly 'YES: <word>' or 'NO'.")


class Kern:
    def __init__(self, modell: str, adapter: str):
        torch.set_num_threads(max(1, (os.cpu_count() or 2) // 2))      # der Controller braucht auch Rechenzeit
        self.tok = AutoTokenizer.from_pretrained(modell)
        self.dtype = datentyp()
        self.model = AutoModelForCausalLM.from_pretrained(modell, dtype=self.dtype)
        self.adapter = ""
        if adapter and (Path(adapter) / "adapter_config.json").exists():
            from peft import PeftModel
            self.model = PeftModel.from_pretrained(self.model, adapter)
            self.adapter = adapter
        self.model.eval()
        n = self.model.config.num_hidden_layers
        self.schicht = n // 2
        self._achsen = None
        self._konzepte = None

    # -- Grundlagen ----------------------------------------------------------
    def _schichten(self):
        m = self.model
        if hasattr(m, "get_base_model"):
            m = m.get_base_model()
        return m.model.layers

    def _ids(self, text: str) -> torch.Tensor:
        return self.tok(text, return_tensors="pt", truncation=True, max_length=MAX_TOKENS)["input_ids"]

    @torch.no_grad()
    def _vorwaerts(self, ids: torch.Tensor):
        out = self.model(input_ids=ids, labels=ids if ids.shape[1] > 1 else None, output_hidden_states=True)
        # hidden_states[0] = Einbettung, [i+1] = Ausgabe von Schicht i
        h = out.hidden_states[self.schicht + 1][0].float()
        nll = float(out.loss) if out.loss is not None else None
        return h, nll

    def _mittel(self, text: str) -> torch.Tensor:
        h, _ = self._vorwaerts(self._ids(text))
        return h[1:].mean(dim=0) if h.shape[0] > 1 else h[0]   # Token 0 trägt riesige Aktivierungen (Attention-Sink)

    def _letzter(self, text: str) -> torch.Tensor:
        h, _ = self._vorwaerts(self._ids(text))
        return h[-1]

    # -- Affekt --------------------------------------------------------------
    def achsen(self) -> dict:
        if self._achsen is None:
            vek = {e: torch.stack([self._mittel(v.format(e=e)) for v in VORLAGEN]).mean(0) for e in EMOTIONEN}
            mitte = torch.stack(list(vek.values())).mean(0)
            zentriert = {e: v - mitte for e, v in vek.items()}
            achse = {}
            for i, name in enumerate(("valenz", "erregung")):
                a = sum(EMOTIONEN[e][i] * v for e, v in zentriert.items())
                achse[name] = a / a.norm()
            neutral = torch.stack([self._mittel(t) for t in NEUTRAL])
            null = {n: float((neutral @ a).mean()) for n, a in achse.items()}
            # Maßstab: Spannweite zwischen den Emotionen entlang der Achse (z-Wert gegenüber neutralen Sätzen)
            skala = {n: float(torch.stack([v @ a for v in vek.values()]).std()) or 1.0 for n, a in achse.items()}
            self._achsen = {"mitte": mitte, "achse": achse, "null": null, "skala": skala,
                            "emotionen": {e: v / v.norm() for e, v in zentriert.items()}}
        return self._achsen

    def lesen(self, texte: list[str]) -> list[dict]:
        a = self.achsen()
        out = []
        for t in texte:
            t = str(t or "").strip()
            if not t:
                out.append(None)
                continue
            h, nll = self._vorwaerts(self._ids(t))
            m = h[1:].mean(0) if h.shape[0] > 1 else h[0]
            werte = {n: math.tanh((float(m @ ax) - a["null"][n]) / a["skala"][n]) for n, ax in a["achse"].items()}
            v = m - a["mitte"]
            vn = v / (v.norm() + 1e-6)
            nahe = sorted(((float(vn @ e), name) for name, e in a["emotionen"].items()), reverse=True)[:3]
            out.append({"ueberraschung": round(nll, 4) if nll is not None else None,
                        "valenz": round(werte["valenz"], 3), "erregung": round(werte["erregung"], 3),
                        "emotionen": [[n, round(s, 3)] for s, n in nahe]})
        return out

    # -- Introspektion (Konzeptinjektion) -------------------------------------
    def konzepte(self) -> dict:
        if self._konzepte is None:
            roh = {k: torch.stack([self._letzter(v.format(k=k)) for v in KONZEPT_VORLAGEN]).mean(0) for k in KONZEPTE}
            mitte = torch.stack(list(roh.values())).mean(0)
            norm = float(torch.stack([r.norm() for r in roh.values()]).median())
            self._konzepte = {"vektoren": {k: (r - mitte) / (r - mitte).norm() for k, r in roh.items()}, "norm": norm}
        return self._konzepte

    def _frage_ids(self) -> torch.Tensor:
        text = self.tok.apply_chat_template([{"role": "user", "content": FRAGE}], tokenize=False,
                                            add_generation_prompt=True)
        return self.tok(text, return_tensors="pt")["input_ids"]

    @torch.no_grad()
    def _antworten(self, vektor: torch.Tensor | None, ab: int) -> str:
        ids = self._frage_ids()
        griff = None
        if vektor is not None:
            def haken(_mod, _inp, ausgabe):
                h = ausgabe[0] if isinstance(ausgabe, tuple) else ausgabe
                if h.shape[1] > 1:                          # Vorlauf: ab dem Beginn der Frage einspeisen
                    h[:, ab:, :] += vektor.to(h.dtype)
                else:                                       # jedes neu erzeugte Token
                    h += vektor.to(h.dtype)
                return ausgabe
            griff = self._schichten()[self.schicht].register_forward_hook(haken)
        try:
            neu = self.model.generate(input_ids=ids, attention_mask=torch.ones_like(ids), max_new_tokens=16,
                                      do_sample=False, pad_token_id=self.tok.eos_token_id)
        finally:
            if griff:
                griff.remove()
        return self.tok.decode(neu[0, ids.shape[1]:], skip_special_tokens=True).strip()

    def introspektion(self, versuche: int, staerke: float, seed: int) -> dict:
        k = self.konzepte()
        rnd = random.Random(seed)
        ab = max(0, self._frage_ids().shape[1] - len(self.tok(FRAGE)["input_ids"]) - 4)
        bericht = {"injiziert": 0, "kontrolle": 0, "treffer": 0, "fehlalarme": 0, "benannt": 0, "beispiele": [],
                   "schicht": self.schicht, "staerke": staerke}
        plan = [True] * versuche + [False] * versuche
        rnd.shuffle(plan)
        for mit in plan:
            konzept = rnd.choice(KONZEPTE) if mit else None
            vek = k["vektoren"][konzept] * staerke * k["norm"] if mit else None
            antwort = self._antworten(vek, ab)
            ja = antwort.upper().lstrip("„\"' ").startswith(("YES", "JA"))
            if mit:
                bericht["injiziert"] += 1
                bericht["treffer"] += ja
                bericht["benannt"] += ja and any(w[:4] in antwort.lower() for w in (konzept.lower(), ENGLISCH[konzept]))
            else:
                bericht["kontrolle"] += 1
                bericht["fehlalarme"] += ja
            if len(bericht["beispiele"]) < 8:
                bericht["beispiele"].append({"konzept": konzept, "antwort": antwort[:80]})
        return bericht

    # -- Konsolidierung (LoRA) -----------------------------------------------
    @torch.no_grad()
    def _nll(self, texte: list[str]) -> float | None:
        werte = []
        for t in texte:
            ids = self._ids(t)
            if ids.shape[1] > 1:
                werte.append(float(self.model(input_ids=ids, labels=ids).loss))
        return round(sum(werte) / len(werte), 4) if werte else None

    def konsolidieren(self, beispiele: list[str], heldout: list[str], allgemein: list[str], ziel: str,
                      schritte: int, lr: float, rang: int, seed: int, zeit_max_s: float = 2700) -> dict:
        from peft import LoraConfig, PeftModel, get_peft_model
        torch.manual_seed(seed)
        vorher = {"eigen": self._nll(heldout), "allgemein": self._nll(allgemein)}
        if isinstance(self.model, PeftModel):              # auf dem bisherigen Adapter weiterlernen
            for n, p in self.model.named_parameters():
                p.requires_grad = "lora_" in n
        else:
            self.model = get_peft_model(self.model, LoraConfig(r=rang, lora_alpha=2 * rang, lora_dropout=0.0,
                                                               target_modules=["q_proj", "v_proj"],
                                                               task_type="CAUSAL_LM"))
        self.model.train()
        opt = torch.optim.AdamW([p for p in self.model.parameters() if p.requires_grad], lr=lr)
        rnd = random.Random(seed)
        verluste, ende = [], time.monotonic() + zeit_max_s
        for _ in range(schritte):
            if time.monotonic() > ende:            # bf16 auf schwacher CPU: lieber weniger Schritte als gar keine
                break
            ids = self._ids(rnd.choice(beispiele))
            if ids.shape[1] < 2:
                continue
            loss = self.model(input_ids=ids, labels=ids).loss
            loss.backward()
            opt.step()
            opt.zero_grad()
            verluste.append(float(loss))
        self.model.eval()
        nachher = {"eigen": self._nll(heldout), "allgemein": self._nll(allgemein)}
        Path(ziel).mkdir(parents=True, exist_ok=True)
        self.model.save_pretrained(ziel)
        return {"eigen_vorher": vorher["eigen"], "eigen_nachher": nachher["eigen"],
                "allgemein_vorher": vorher["allgemein"], "allgemein_nachher": nachher["allgemein"],
                "schritte": len(verluste), "datentyp": str(self.dtype).replace("torch.", ""), "verlust_anfang": round(sum(verluste[:5]) / max(1, len(verluste[:5])), 4),
                "verlust_ende": round(sum(verluste[-5:]) / max(1, len(verluste[-5:])), 4)}


def main():
    modell, adapter = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "")
    kern = Kern(modell, adapter)

    def verarbeite(d: dict) -> dict:
        art = d.get("art")
        if art == "info":
            return {"schichten": kern.model.config.num_hidden_layers, "schicht": kern.schicht,
                    "adapter": kern.adapter, "torch": torch.__version__, "datentyp": str(kern.dtype)}
        if art == "lesen":
            return {"ergebnisse": kern.lesen([str(t) for t in d.get("texte") or []][:32])}
        if art == "introspektion":
            return kern.introspektion(int(d.get("versuche", 12)), float(d.get("staerke", 0.5)), int(d.get("seed", 0)))
        if art == "konsolidieren":
            return kern.konsolidieren([str(t) for t in d["beispiele"]], [str(t) for t in d["heldout"]],
                                      [str(t) for t in d["allgemein"]], str(d["ziel"]), int(d.get("schritte", 40)),
                                      float(d.get("lr", 2e-4)), int(d.get("rang", 8)), int(d.get("seed", 0)),
                                      float(d.get("zeit_max_s", 2700)))
        raise ValueError(f"unbekannte Anfrage {art!r}")

    dienen(verarbeite)


if __name__ == "__main__":
    main()
