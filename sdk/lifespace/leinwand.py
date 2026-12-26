"""Leinwände: interaktive Darstellungen im Chat der Weboberfläche (beliebiges HTML/CSS/JS – Zeichnung,
Diagramm, Spielbrett, 3D-Ansicht …). Läuft im Browser isoliert; Netz nur zu festen Bibliotheks-CDNs.

    lw = lifespace.leinwand.erstellen("Go-Brett", html, schnittstelle="sendet {zug}, empfängt {zug}")
    lifespace.events.publish("dialog.antwort", {"text": "Dein Zug!", "leinwaende": [lw["id"]]})   # nur der Geist: Skripte schreiben nicht in den Dialog
    lifespace.leinwand.senden(lw["id"], {"zug": "Q16"})       # → lifespace.empfangen(fn) im Dokument
    info = lifespace.leinwand.lesen(lw["id"])                 # Titel, Schnittstelle, Zustand, Fehler, Nachrichten

Im Dokument steht ``lifespace`` bereit: ``bereit(fn)``, ``empfangen(fn)``, ``speichern(zustand)``,
``senden(text, daten, {antwort, bild})`` (Ereignis ``leinwand.eingabe``, nie im Dialog; nur mit ``antwort: true`` antwortet
der Geist, und zwar in der Leinwand; nur direkt nach einer Handlung des Menschen, nie beim Laden oder aus ``empfangen``),
``thema``.
"""

from __future__ import annotations

from .client import default_client


def erstellen(titel: str, html: str, schnittstelle: str = "", ersetzt: str = "", zustand_uebernehmen: bool = False) -> dict:
    """Legt eine Leinwand an → ``{"id", "url"}``. ``schnittstelle``: welche Nachrichten sie sendet/versteht.
    ``ersetzt``: ID einer eigenen Leinwand, deren neue Fassung (Reparatur, Änderung) dies ist – die alte zeigt
    der Chat dann nicht mehr an. ``zustand_uebernehmen``: Die neue Fassung startet mit dem gespeicherten Zustand der alten
    (``bereit(zustand)``), eine laufende Partie geht also weiter."""
    params = {"titel": titel, "html": html, "schnittstelle": schnittstelle}
    if ersetzt:
        params["ersetzt"] = ersetzt
        if zustand_uebernehmen:
            params["zustand_uebernehmen"] = True
    return default_client().call("leinwand.erstellen", params)


def senden(leinwand_id: str, nachricht) -> int:
    """Nachricht (JSON) an die Leinwand; liefert die laufende Nummer."""
    return default_client().call("leinwand.senden", {"id": leinwand_id, "nachricht": nachricht})["seq"]


def lesen(leinwand_id: str, mit_html: bool = False) -> dict:
    return default_client().call("leinwand.lesen", {"id": leinwand_id, "mit_html": mit_html})
