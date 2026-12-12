"""Beispiel-Skript: spricht über den Controller mit dem LLM und merkt sich, wie oft es lief.

Zeigt außerdem, dass es aus der Sandbox heraus keinen direkten Netzzugang gibt.
"""

import json
import socket
from pathlib import Path

import lifespace

state_file = Path("zustand.json")
state = json.loads(state_file.read_text()) if state_file.exists() else {"laeufe": 0}
state["laeufe"] += 1

print("Controller:", lifespace.ping())
print("Ich bin:", lifespace.whoami(), "– Lauf Nr.", state["laeufe"])

try:
    socket.create_connection(("1.1.1.1", 443), timeout=2)
    print("Netzwerk: direkt erreichbar (sollte nicht passieren!)")
except OSError as exc:
    print("Netzwerk: kein direkter Zugang –", exc)

print("LLM:", lifespace.llm.ask("Sag in einem Satz Hallo aus der Sandbox."))

print("LLM (gestreamt): ", end="")
for text in lifespace.llm.stream([{"role": "user", "content": "Zähle von 1 bis 5."}]):
    print(text, end="", flush=True)
print()

state_file.write_text(json.dumps(state))
