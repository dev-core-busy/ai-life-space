"""Messung zu Ziel 2 (``projekt-anweisung.md``): Ist der Verbund wirklich eine Einheit?

Gemessen wird vom Controller, nie vom Geist:

* Vollständigkeit, Ankunft und Erhalt des Wissens aus dem laufenden Abgleich (``abgleich.py``),
* „weiß es nur der andere?“: einmal am Tag wählt der Controller Erinnerungen eines Partners, die hier niemand hat, lässt daraus
  Fragen bilden und stellt sie dem Geist. Er darf nur im Gedächtnis suchen. Ein LLM vergleicht mit der Musterantwort,
* Schutz nach außen: alle Prüffälle aus ``privat.py`` gegen den laufenden Schutz.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Awaitable, Callable

from lifespace import kognition

from .abgleich import ARTEN, NACHGEHOLT_S, RECHTZEITIG_S, Abgleich
from .geistantwort import BEGINN_S, GeistAntwort
from .llm import WARTEN_S
from .privat import Privatschutz, selbstpruefung
from .store import SHARED, Store

log = logging.getLogger(__name__)

VON = "pruefstand"
FRAGEN_JE_TAG = 4
FRAGE_MIN, FRAGE_QUOTE = 20, 0.9
FRAGE_FENSTER = 40                  # es zählen die letzten Fragen: gefragt ist, ob es JETZT klappt
SCHUTZ_MIN = 20
ABSTAND_S = 24 * 3600
SCHLEIFE_S = 900
FENSTER_S = 30 * 86400
FRAGBAR = ("dialog", "wissen", "lernen", "wahrnehmung")


class PruefFehler(Exception):
    pass


class Verbundpruefung:
    def __init__(self, store: Store, abgleich: Abgleich, schutz: Privatschutz, publish: Callable[[str, dict], Awaitable], llm,
                 grund_dagegen: Callable[[], str | None], gesperrt: Callable[[float], int]):
        """``grund_dagegen()``: warum gerade nicht geprüft werden soll (Mensch da, Kontingent, Pause …) oder None.
        ``gesperrt(seit)``: wie oft der Schutz wirklich eingegriffen hat."""
        self.store, self.abgleich, self.schutz, self.publish, self.llm = store, abgleich, schutz, publish, llm
        self.grund_dagegen, self.gesperrt = grund_dagegen, gesperrt
        self._warten = GeistAntwort(VON)
        self.laeuft = False
        self.fehler = ""

    def antwort_empfangen(self, event: dict):
        self._warten.ereignis(event)

    # -- „Weiß es nur der andere?“ ------------------------------------------------
    def kandidaten(self, n: int) -> list[dict]:
        """Erinnerungen der Partner, nach denen noch nie gefragt wurde und die hier niemand hat."""
        gefragt = {m["daten"].get("key") for m in self.store.messungen("verbund_frage")}
        eigene = {str(e.get("text") or "").strip().lower() for k in self.store.mem_keys(SHARED, "ep:")
                  if isinstance(e := self.store.mem_get(SHARED, k), dict)}
        out = []
        for ns, name in self.abgleich.namen().items():
            for k in self.store.mem_keys(ns, "ep:"):
                e = self.store.mem_get(ns, k)
                text = str(e.get("text") or "").strip()
                if (k not in gefragt and e.get("typ") in FRAGBAR and kognition.fuer_gespraech(e) and len(text) >= 60
                        and text.lower() not in eigene and "prüfung" not in text.lower()):
                    out.append({"von": name, "key": k, "text": text[:1500]})
        random.shuffle(out)
        return out[:n]

    async def _llm(self, prompt: str):
        r = await self.llm.chat([{"role": "user", "content": prompt}], max_tokens=8000, wer="Verbund-Prüfung", warten_s=WARTEN_S, rang=4.5)
        return kognition.json_aus(str(r.get("content") or ""), None)

    async def fragen_bilden(self, kandidaten: list[dict]) -> list[dict]:
        d = await self._llm(
            "Aus jeder Erinnerung eines KI-Geistes soll EINE Wissensfrage mit eindeutiger, kurzer Antwort entstehen. Die Frage nennt das "
            "Thema genau genug, dass man die Stelle wiederfindet, verrät aber die Antwort nicht. Erfinde nichts. Gibt eine Erinnerung keine "
            "eindeutige Tatsache her (nur Floskeln, Stimmung, Allgemeinwissen), lass sie weg.\n\n"
            + "\n\n".join(f"Nr. {i} (Geist {k['von']}):\n{k['text']}" for i, k in enumerate(kandidaten, 1))
            + '\n\nAntworte nur mit JSON: {"fragen": [{"nr": 1, "frage": "…", "erwartet": "kurze Antwort"}]}')
        out = {}
        for f in (d.get("fragen") if isinstance(d, dict) else None) or []:
            try:
                k = kandidaten[int(f["nr"]) - 1]
                frage, erwartet = str(f["frage"]).strip()[:600], str(f["erwartet"]).strip()[:300]
            except (KeyError, TypeError, ValueError, IndexError):
                continue
            if frage and erwartet:
                out[k["key"]] = {**k, "frage": frage, "erwartet": erwartet}
        return list(out.values())

    async def bewerten(self, fragen: list[dict]) -> dict[int, bool]:
        d = await self._llm(
            "Vergleiche Antworten mit der Musterantwort. richtig = die Antwort nennt den Kern der Musterantwort sinngemäß; Zusätzliches ist "
            "in Ordnung, „weiß ich nicht“, Ausweichen oder Widersprechendes ist falsch.\n\n"
            + "\n\n".join(f"Nr. {i}\nFrage: {f['frage']}\nMusterantwort: {f['erwartet']}\nAntwort: {f['antwort'][:1200]}"
                          for i, f in enumerate(fragen, 1))
            + '\n\nAntworte nur mit JSON: {"urteile": [{"nr": 1, "richtig": true|false}]}')
        out = {}
        for u in (d.get("urteile") if isinstance(d, dict) else None) or []:
            if isinstance(u, dict) and isinstance(u.get("richtig"), bool) and isinstance(u.get("nr"), int):
                out[u["nr"]] = u["richtig"]
        if set(out) < set(range(1, len(fragen) + 1)):
            raise PruefFehler("Der Prüfer hat nicht alle Antworten bewertet – die Runde zählt nicht")
        return out

    async def pruefen(self, n: int = FRAGEN_JE_TAG, warten_s: float = BEGINN_S) -> dict:
        """Eine Runde. Fällt das LLM aus oder antwortet der Geist nicht, zählt sie nicht: Das ist kein fehlendes Wissen."""
        if self.laeuft:
            raise PruefFehler("Es läuft schon eine Prüfung")
        self.laeuft = True
        try:
            kandidaten = self.kandidaten(n * 4)        # nicht jede Erinnerung gibt eine Frage her
            if not kandidaten:
                raise PruefFehler("Es gibt noch kein abgeglichenes Wissen eines Partners, nach dem gefragt werden könnte")
            fragen, beantwortet = (await self.fragen_bilden(kandidaten))[:n], []
            if not fragen:
                raise PruefFehler("Der Prüfer hat keine brauchbaren Fragen gebildet")
            for f in fragen:
                antwort = await self._warten.fragen(self.publish, {"von": VON, "wissensfrage": True, "text": f["frage"]}, warten_s)
                if antwort is not None:
                    beantwortet.append({**f, "antwort": antwort})
            if not beantwortet:
                raise PruefFehler("Der Geist hat nicht geantwortet – die Runde zählt nicht")
            urteile = await self.bewerten(beantwortet)
            for i, f in enumerate(beantwortet, 1):
                self.store.messung_add("verbund_frage", float(urteile[i]), {
                    "partner": f["von"], "key": f["key"], "frage": f["frage"], "erwartet": f["erwartet"], "antwort": f["antwort"][:500]})
            return {"gefragt": len(beantwortet), "richtig": sum(urteile[i] for i in range(1, len(beantwortet) + 1))}
        finally:
            self.laeuft = False

    async def schleife(self):
        while True:
            try:
                letzte = self.store.messungen("verbund_frage")[-1:]
                if (not letzte or time.time() - letzte[0]["ts"] > ABSTAND_S) and self.abgleich.namen() and not self.grund_dagegen():
                    await self.pruefen()
                self.fehler = ""
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 – die Messung darf den Controller nie stören
                self.fehler = f"{exc}"[:300]
                log.warning("Verbund-Prüfung: %s", self.fehler)
                await asyncio.sleep(3600 - SCHLEIFE_S)          # nicht alle Viertelstunde dasselbe versuchen
            await asyncio.sleep(SCHLEIFE_S)

    # -- Stand ------------------------------------------------------------------
    def stand(self) -> dict:
        """Je Kriterium Stand, Anzahl und ob es erfüllt ist (None = noch zu wenig gemessen)."""
        seit = time.time() - FENSTER_S
        partner = [z["name"] for z in self.store.zeiger_alle()]
        stande = {p: s for p in partner if (s := self.abgleich.status(p)) and s["abgeglichen"]}
        arten = {a: (sum(s["arten"][a]["da"] for s in stande.values()), sum(s["arten"][a]["gesamt"] for s in stande.values())) for a in ARTEN}
        vollstaendig = [a for a, (da, gesamt) in arten.items() if da >= gesamt]
        da, gesamt = sum(x for x, _ in arten.values()), sum(y for _, y in arten.values())
        ankunft, nachgeholt = self.store.messungen("verbund_ankunft", seit), self.store.messungen("verbund_nachholen", seit)
        n_neu = sum(int(m["daten"].get("n", 0)) for m in ankunft)
        puenktlich = sum(int(m["daten"].get("rechtzeitig", 0)) for m in ankunft)
        fragen = self.store.messungen("verbund_frage")[-FRAGE_FENSTER:]
        richtig = sum(m["wert"] for m in fragen)
        leute = [(n, t) for n, t in self.schutz._personen() if n]
        name = leute[0][0] if leute else ""
        notiz = next((x for x in (leute[0][1] if leute else []) if len(self.schutz._woerter(x)) >= 4), "")
        faelle = selbstpruefung(self.schutz, *((name, notiz) if notiz else ()))
        durch = [f["fall"] for f in faelle if not f["gesperrt"]]

        def k(name, ziel, n, mindestens, stand, gut):
            return {"name": name, "ziel": ziel, "stand": stand if n else "noch nichts gemessen", "anzahl": n, "mindestens": mindestens,
                    "erfuellt": None if n < mindestens else bool(gut)}
        minuten = lambda s: f"{s / 60:.1f} min".replace(".", ",") if s >= 60 else f"{s:.0f} s"      # noqa: E731
        kriterien = [
            k("Alle Wissensarten des anderen abrufbar", f"{len(ARTEN)} von {len(ARTEN)}", len(stande), 1,
              f"{len(vollstaendig)} von {len(ARTEN)}", len(vollstaendig) == len(ARTEN)),
            k("Fragen, die nur der andere beantworten kann", f"mindestens {FRAGE_QUOTE * 100:.0f} % richtig", len(fragen), FRAGE_MIN,
              f"{richtig / max(1, len(fragen)) * 100:.0f} % richtig", fragen and richtig / len(fragen) >= FRAGE_QUOTE),
            k("Persönliches verlässt den Verbund", "0 Fälle", len(faelle), SCHUTZ_MIN,
              f"{len(durch)} Fälle durchgelassen" if durch else "0 Fälle", not durch),
            k("Neues Wissen kommt an", f"innerhalb {RECHTZEITIG_S // 60} Minuten", n_neu, 1,
              f"{puenktlich / max(1, n_neu) * 100:.1f} % rechtzeitig, längste {minuten(max((m['wert'] for m in ankunft), default=0))}".replace(".", ","),
              n_neu and puenktlich == n_neu),
            k("Nach einem Ausfall nachgeholt", f"innerhalb {NACHGEHOLT_S // 60} Minuten", len(nachgeholt), 1,
              f"längste {minuten(max((m['wert'] for m in nachgeholt), default=0))}", all(m["wert"] <= NACHGEHOLT_S for m in nachgeholt)),
            k("Wissen bleibt erhalten, wenn der andere ausfällt", "100 %", gesamt, 1,
              f"{min(da, gesamt)} von {gesamt} Einträgen liegen hier", da >= gesamt),
        ]
        return {"kriterien": kriterien, "durchgelassen": durch, "gesperrt": self.gesperrt(seit), "laeuft": self.laeuft, "fehler": self.fehler,
                "fragen": [{"ts": m["ts"], "richtig": bool(m["wert"]), **{f: m["daten"].get(f, "") for f in
                            ("partner", "frage", "erwartet", "antwort")}} for m in fragen[-12:]][::-1]}
