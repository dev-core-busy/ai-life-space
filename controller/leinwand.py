"""Leinwände: vom Geist erzeugte, interaktive Darstellungen im Chat – beliebiges HTML/CSS/JS
(SVG, Canvas, WebGL/3D, Spielbretter, Diagramme, Simulationen …).

Sicherheit: Eine Leinwand ist fremder Code und läuft im Browser nur isoliert:

* ``GET /api/leinwand/<id>`` liefert das Dokument mit ``Content-Security-Policy: sandbox allow-scripts …``
  (auch beim direkten Öffnen in einem eigenen Tab) – eigener, undurchsichtiger Ursprung: kein Zugriff auf
  Cookies, Sitzung, ``/api/rpc`` oder die Oberfläche. Netz nur zu den festen Bibliotheks-CDNs (``BIBLIOTHEKEN``),
  keine Formulare, keine Rahmen.
* Die Oberfläche holt das Dokument und bettet es als ``<iframe sandbox="allow-scripts" srcdoc=…>`` ein (eigener,
  undurchsichtiger Ursprung; dieselbe CSP steht als ``<meta>`` im Dokument). Sie spricht mit ihr nur über
  ``postMessage``; welche Leinwand spricht, erkennt sie am Absender-Fenster, nicht an Angaben in der Nachricht.

Die Brücke (``BRUECKE``) wird vor den Inhalt gesetzt und stellt im Dokument ``lifespace`` bereit::

    lifespace.bereit(zustand => …)          // nach dem Laden, mit dem zuletzt gespeicherten Zustand (oder null)
    lifespace.empfangen(nachricht => …)     // Nachrichten des Geistes (auch verpasste, der Reihe nach)
    lifespace.speichern(zustand)            // dauerhaft speichern (übersteht Neuladen)
    lifespace.senden(text, daten, {antwort, bild})   // an den Geist (nie in den Dialog)
    lifespace.thema                         // "hell" | "dunkel"

``senden`` gilt nur als Folge einer echten Handlung des Menschen in der Leinwand (Klick, Berührung, Taste in den
letzten ``SENDEN_NACH_HANDLUNG_MS``) und nie aus ``empfangen`` heraus. Sonst schickt jede Leinwand beim Öffnen des
Chats „Spiel bereit“ an den Geist, und Zug des Geistes → Meldung der Leinwand → Zug des Geistes … wird zur Schleife.
Einzige Ausnahme: Aus ``empfangen`` heraus darf eine Leinwand mit ``antwort: true`` eine Nachricht des Geistes ablehnen
(ungültiger Zug), höchstens ``ABLEHNEN_MAX``-mal je Handlung des Menschen – sonst wartet sie ewig auf den nächsten Zug.

Was in einer Leinwand geschieht, steht nie im Dialog (Benutzer, 23.12.: ein Go-Brett schrieb jeden Zug hinein, und der
Geist antwortete auf jeden, bis das Token-Limit erreicht war): Es geht als Ereignis ``leinwand.eingabe`` an den Geist, der
nur den letzten Stand behält. Mit ``antwort: true`` antwortet er – in der Leinwand, nicht im Dialog.
"""

from __future__ import annotations

import re

SENDEN_NACH_HANDLUNG_MS = 10000
ABLEHNEN_MAX = 4

BIBLIOTHEKEN = ("https://cdn.jsdelivr.net", "https://unpkg.com", "https://cdnjs.cloudflare.com", "https://esm.sh")


def csp(meta: bool = False) -> str:
    """Richtlinie als HTTP-Kopfzeile bzw. (``meta``) für ``<meta http-equiv>`` – dort gibt es kein ``sandbox``
    und kein ``frame-ancestors``; die Isolation übernimmt dann das ``sandbox``-Attribut des iframes."""
    cdn = " ".join(BIBLIOTHEKEN)
    return "; ".join(([] if meta else ["sandbox allow-scripts allow-pointer-lock"]) + [
        "default-src 'none'",
        f"script-src 'unsafe-inline' 'unsafe-eval' blob: {cdn}",
        f"style-src 'unsafe-inline' {cdn}",
        f"font-src data: {cdn}",
        f"img-src data: blob: {cdn}",
        "media-src data: blob:",
        f"connect-src {cdn}",
        "worker-src blob:",
        "frame-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
    ] + ([] if meta else ["frame-ancestors 'self'"]))


BRUECKE = r"""<script>/* lifespace-Brücke (vom Controller eingefügt) */
(function () {
  "use strict";
  var SENDEN_MS = @SENDEN_MS@, ABLEHNEN_MAX = @ABLEHNEN_MAX@, abgelehnt = 0;
  var oben = window.parent !== window ? window.parent : null;
  var post = function (m) { if (oben) { m.lifespace = 1; oben.postMessage(m, "*"); } };
  var bereitFns = [], empfFns = [], schlange = [], geladen = false, seq = 0, fehlerN = 0, init = null;
  var handlung = 0, imEmpfang = false;          // senden nur nach echter Handlung des Menschen, nie aus empfangen
  ["pointerdown", "mousedown", "touchstart", "keydown"].forEach(function (t) {
    window.addEventListener(t, function (e) { if (e.isTrusted) { handlung = Date.now(); abgelehnt = 0; } }, true);
  });
  var melde = function (text) {
    if (fehlerN++ < 5) post({typ: "fehler", text: String(text).slice(0, 1000)});
    try { console.error("[Leinwand]", text); } catch (e) {}
  };
  var rufe = function (fn, arg) { try { fn(arg); } catch (e) { melde((e && e.stack) || e); } };
  var flush = function () {
    if (!geladen || !empfFns.length) return;
    while (schlange.length) {
      var m = schlange.shift();
      if (m.seq <= seq) continue;
      seq = m.seq;
      imEmpfang = true;
      try { for (var i = 0; i < empfFns.length; i++) rufe(empfFns[i], m.nachricht); } finally { imEmpfang = false; }
    }
  };
  var bild = function (quelle) {
    return new Promise(function (fertig) {
      if (!quelle) return fertig(null);
      var url;
      try { url = typeof quelle === "string" ? quelle : quelle.toDataURL("image/png"); } catch (e) { melde(e); return fertig(null); }
      if (!/^data:image\//.test(url)) return fertig(null);
      var img = new Image();
      img.onload = function () {
        var s = Math.min(1, 768 / Math.max(img.width, img.height, 1));
        var c = document.createElement("canvas");
        c.width = Math.max(1, Math.round(img.width * s)); c.height = Math.max(1, Math.round(img.height * s));
        var g = c.getContext("2d"); g.fillStyle = "#fff"; g.fillRect(0, 0, c.width, c.height);
        g.drawImage(img, 0, 0, c.width, c.height);
        var q = 0.85, d = c.toDataURL("image/jpeg", q);
        while (d.length > 160000 && q > 0.3) { q -= 0.15; d = c.toDataURL("image/jpeg", q); }
        fertig(d.length > 160000 ? null : d);
      };
      img.onerror = function () { fertig(null); };
      img.src = url;
    });
  };
  var api = {
    id: null, zustand: null, thema: "hell",
    bereit: function (fn) { if (geladen) rufe(fn, api.zustand); else bereitFns.push(fn); },
    empfangen: function (fn) { empfFns.push(fn); flush(); },
    speichern: function (zustand) {
      var json;
      try { json = JSON.stringify(zustand === undefined ? null : zustand); } catch (e) { melde("speichern: " + e); return false; }
      api.zustand = JSON.parse(json);
      post({typ: "speichern", zustand: json, seq: seq});
      return true;
    },
    senden: function (text, daten, optionen) {
      var ablehnung = imEmpfang && !!optionen && optionen.antwort === true && abgelehnt < ABLEHNEN_MAX;
      if (ablehnung) abgelehnt++;
      else if (imEmpfang || !handlung || Date.now() - handlung > SENDEN_MS) {
        try { console.warn("[Leinwand] senden verworfen: nur direkt nach einer Handlung des Menschen erlaubt"); } catch (e) {}
        return Promise.resolve(false);
      }
      var json = null;
      try { json = daten === undefined ? null : JSON.stringify(daten); } catch (e) { melde("senden: " + e); }
      return bild(optionen && optionen.antwort === true && optionen.bild).then(function (b) {
        post({typ: "senden", text: String(text || "").slice(0, 4000), daten: json, bild: b, nutzer: true,
              antwort: !!(optionen && optionen.antwort === true)});
        return true;
      });
    }
  };
  Object.defineProperty(window, "lifespace", {value: api, writable: false, configurable: false});
  try { window.localStorage.length; } catch (e) {          // im Sandbox-Ursprung gesperrt: flüchtiger Ersatz
    var speicher = {};
    var ersatz = {getItem: function (k) { return k in speicher ? speicher[k] : null; },
                  setItem: function (k, v) { speicher[k] = String(v); }, removeItem: function (k) { delete speicher[k]; },
                  clear: function () { speicher = {}; }, key: function (i) { return Object.keys(speicher)[i] || null; },
                  get length() { return Object.keys(speicher).length; }};
    try { Object.defineProperty(window, "localStorage", {value: ersatz}); Object.defineProperty(window, "sessionStorage", {value: ersatz}); } catch (e2) {}
  }
  window.addEventListener("error", function (e) {
    melde((e.message || "Fehler") + (e.lineno ? " (Zeile " + e.lineno + ")" : ""));
  });
  window.addEventListener("unhandledrejection", function (e) { melde("Promise: " + ((e.reason && e.reason.stack) || e.reason)); });
  document.addEventListener("securitypolicyviolation", function (e) {
    melde("Blockiert: " + (e.blockedURI || "?") + " (" + e.violatedDirective + ") – nur Inhalte direkt im Dokument "
          + "und Bibliotheken von cdn.jsdelivr.net, unpkg.com, cdnjs.cloudflare.com, esm.sh sind erlaubt");
  });
  var start = function () {
    if (init) {
      api.id = init.id || null; api.thema = init.thema === "dunkel" ? "dunkel" : "hell";
      api.zustand = init.zustand === undefined ? null : init.zustand; seq = +init.seq || 0;
    }
    document.documentElement.setAttribute("data-thema", api.thema);
    geladen = true;
    var fns = bereitFns; bereitFns = [];
    for (var i = 0; i < fns.length; i++) rufe(fns[i], api.zustand);
    flush();
    if (window.ResizeObserver && document.body) {
      // Platzbedarf melden; die Oberfläche passt Höhe und Maßstab des Rahmens an (lwAnpassen in index.html).
      var letzteH = 0, letzteB = 0, kleiner = 0, schrumpfen = true, melden = function (ev) {
        if (!window.innerWidth) return;                // Seite gerade nicht sichtbar: Maße wären sinnlos
        var e = document.documentElement, k = document.body, b = 0;
        // Ein Scrollbalken macht den Inhalt schmaler und damit oft gerade passend – er hielte sich selbst am Leben
        var balken = e.clientWidth < window.innerWidth, vorher = e.style.overflow;
        if (balken) e.style.overflow = "hidden";
        var h = Math.ceil(e.scrollHeight);
        if (h > window.innerHeight) {
          if (Date.now() - kleiner < 400) schrumpfen = false;     // eben verkleinert und schon zu klein: nicht pendeln
        } else if (schrumpfen) {                       // scrollHeight ist nie kleiner als das Fenster: Unterkante suchen
          var u = k.getBoundingClientRect().bottom + (parseFloat(getComputedStyle(k).marginBottom) || 0);
          for (var i = 0; i < k.children.length; i++) u = Math.max(u, k.children[i].getBoundingClientRect().bottom);
          h = Math.min(h, Math.ceil(u + window.scrollY));
        }
        if (e.scrollWidth > window.innerWidth + 1) b = Math.ceil(e.scrollWidth);      // 0 = passt in die Breite
        if (balken) e.style.overflow = vorher;
        // Schon 1 px zu viel bringt einen Scrollbalken: Wachsen immer melden, nur kleines Schrumpfen nicht
        if (h <= letzteH && letzteH - h <= 2 && b === letzteB) return;
        if (h < letzteH) kleiner = Date.now();
        letzteH = h; letzteB = b;
        post({typ: "hoehe", px: h, breite: b, fenster: !!(ev && ev.type === "resize")});   // fenster: Folge der Anpassung
      };
      var beobachter = new ResizeObserver(melden);
      beobachter.observe(document.body);
      for (var n = 0; n < document.body.children.length; n++) beobachter.observe(document.body.children[n]);
      window.addEventListener("resize", melden);
      melden();
    }
  };
  var dom = new Promise(function (f) { document.readyState === "loading" ? document.addEventListener("DOMContentLoaded", f) : f(); });
  var antwort = new Promise(function (f) {
    if (!oben) return f();
    setTimeout(f, 4000);                              // ohne Oberfläche (eigener Tab) trotzdem starten
    window.addEventListener("message", function (e) {
      if (e.source !== oben || !e.data || e.data.lifespace !== 1) return;
      var d = e.data;
      if (d.typ === "init" && !geladen && !init) { init = d; f(); }
      else if (d.typ === "nachricht" && typeof d.seq === "number") { schlange.push(d); flush(); }
      else if (d.typ === "thema") { api.thema = d.thema === "dunkel" ? "dunkel" : "hell"; document.documentElement.setAttribute("data-thema", api.thema); }
    });
  });
  Promise.all([dom, antwort]).then(start);
  post({typ: "hallo"});
})();
</script>
""".replace("@SENDEN_MS@", str(SENDEN_NACH_HANDLUNG_MS)).replace("@ABLEHNEN_MAX@", str(ABLEHNEN_MAX))

_DOCTYPE = re.compile(r"^﻿?\s*<!doctype[^>]*>", re.IGNORECASE)
_DOKUMENT = re.compile(r"<html[\s>]|<head[\s>]|<body[\s>]", re.IGNORECASE)


def dokument(html: str) -> str:
    """HTML der Leinwand mit vorangestellter Richtlinie und Brücke; Bruchstücke (nur SVG, nur ``<div>`` …)
    werden zum Dokument."""
    html = str(html or "")
    kopf = f'<meta http-equiv="Content-Security-Policy" content="{csp(meta=True)}">\n' + BRUECKE
    if m := _DOCTYPE.match(html):
        return html[:m.end()] + "\n" + kopf + html[m.end():]
    if _DOKUMENT.search(html[:2000]):
        return "<!DOCTYPE html>\n" + kopf + html
    return ("<!DOCTYPE html>\n<html lang=\"de\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n" + kopf
            + "<style>html,body{margin:0;font-family:system-ui,sans-serif}"
              "[data-thema=dunkel] body{background:#1c2027;color:#e6e9ee}</style></head>\n<body>\n"
            + html + "\n</body></html>")
