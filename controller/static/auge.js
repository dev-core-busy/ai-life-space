/* Auge an jedem Kennwortfeld (Oberfläche und Anmeldeseite): Eingabe anzeigen bzw. verbergen.
 *
 * Auch Felder, die erst später entstehen (LLM-Profile, Dialoge), bekommen es über den Beobachter. Felder mit
 * data-geheim="<bereich>" haben einen gespeicherten Wert, der nie mit der Seite kommt. Ist so ein Feld leer, fragt
 * das Auge Auge.holen (setzt die Oberfläche); beim Verbergen verschwindet ein geholter Wert wieder aus der Seite.
 * Der Gast bekommt kein Auge – gesperrt ist der Abruf für ihn im Server.
 */
const Auge = (() => {
  const OFFEN = '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>';
  const ZU = '<path d="M10.6 5.1A10.9 10.9 0 0 1 12 5c6.4 0 10 7 10 7a18 18 0 0 1-2.4 3.4M6.3 6.4A17.6 17.6 0 0 0 2 12s3.6 7 10 7a10.5 10.5 0 0 0 5.4-1.5M9.9 9.9a3 3 0 0 0 4.2 4.2M3 3l18 18"/>';
  const geholt = new WeakMap();                  // Feld → vom Server geholter Wert
  const knoepfe = new WeakMap();
  const api = {zeigen, verbergen, holen: null, gesperrt: () => document.body.classList.contains("nur-lesen")};

  const stil = document.createElement("style");
  stil.textContent = `
    .pw-feld { position: relative; display: block; flex: 1; min-width: 0; }
    .pw-feld > input { width: 100%; padding-right: 36px; }
    .pw-feld > input::-ms-reveal { display: none; }
    .pw-feld > .auge { position: absolute; right: 3px; top: 50%; transform: translateY(-50%); display: flex; align-items: center;
      justify-content: center; width: 30px; height: 26px; margin: 0; padding: 0; background: none; border: 0; border-radius: 5px;
      color: var(--muted); cursor: pointer; }
    .pw-feld > .auge:hover { color: var(--text); }
    .pw-feld > .auge:focus-visible { outline: 2px solid var(--accent); }
    .pw-feld > .auge:disabled { opacity: .5; cursor: progress; }
    body.nur-lesen .auge { display: none; }`;
  document.head.append(stil);

  function beschriften(feld) {
    const k = knoepfe.get(feld), offen = feld.type !== "password";
    if (!k) return;
    k.innerHTML = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"
      stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${offen ? ZU : OFFEN}</svg>`;
    k.title = offen ? "Kennwort verbergen" : "Kennwort anzeigen";
    k.setAttribute("aria-label", k.title);
    k.setAttribute("aria-pressed", offen);
  }
  async function zeigen(feld) {
    if (api.gesperrt()) return;
    if (feld.dataset.geheim && !feld.value && api.holen) {
      const k = knoepfe.get(feld);
      k.disabled = true;
      let wert;
      try { wert = await api.holen(feld); } finally { k.disabled = false; }
      if (wert === undefined) return;            // abgebrochen oder abgelehnt: Feld bleibt, wie es ist
      if (wert && !feld.value) { feld.value = wert; geholt.set(feld, wert); }
    }
    feld.type = "text";
    beschriften(feld);
  }
  function verbergen(feld) {
    if (geholt.has(feld) && feld.value === geholt.get(feld)) feld.value = "";   // unverändert: leer = bleibt gespeichert
    geholt.delete(feld);
    feld.type = "password";
    beschriften(feld);
  }
  function versorgen(feld) {
    if (knoepfe.has(feld)) return;
    const huelle = document.createElement("span"), k = document.createElement("button");
    huelle.className = "pw-feld";
    k.type = "button"; k.className = "auge";
    knoepfe.set(feld, k);
    feld.autocapitalize = "none"; feld.spellcheck = false;      // sichtbar ist es ein Textfeld: nichts „verbessern“
    feld.before(huelle); huelle.append(feld, k);
    k.onclick = () => feld.type === "password" ? zeigen(feld) : verbergen(feld);
    feld.form?.addEventListener("reset", () => verbergen(feld));
    beschriften(feld);
  }
  const alle = w => { if (w.matches?.('input[type="password"]')) versorgen(w); w.querySelectorAll?.('input[type="password"]').forEach(versorgen); };
  alle(document);
  new MutationObserver(ms => ms.forEach(m => m.addedNodes.forEach(alle))).observe(document.documentElement, {childList: true, subtree: true});
  return api;
})();
