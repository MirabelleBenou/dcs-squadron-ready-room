"""Lot « Le Caddy livré » -- le proxy HTTPS de l'option A du guide : `compose.caddy.yml` monte le `Caddyfile`, dont le filtre
tient le secret de l'adresse « Mon agenda » hors des journaux d'erreur.

Les deux fichiers sont à la racine du dépôt et dans l'archive de déploiement. Hors ligne : la règle du filtre se rejoue avec
`re`, dont la syntaxe lit ce motif comme celle de Caddy.
"""
from __future__ import annotations

import re
from pathlib import Path

_RACINE = Path(__file__).resolve().parent.parent


def _lire(fichier: str) -> str:
    return (_RACINE / fichier).read_text(encoding="utf-8")


def test_compose_monte_le_caddyfile():
    lignes = [ligne.strip() for ligne in _lire("compose.caddy.yml").splitlines()]
    assert "- ./Caddyfile:/etc/caddy/Caddyfile:ro" in lignes
    assert "BASE_URL: ${BASE_URL}" in lignes
    assert not any(ligne.startswith("command:") for ligne in lignes)


def test_le_filtre_masque_l_agenda_et_laisse_le_reste():
    caddyfile = _lire("Caddyfile")
    [(motif, remplacement)] = re.findall(r"^\s*request>uri regexp (\S+) (\S+)$", caddyfile, re.MULTILINE)
    assert re.sub(motif, remplacement, "/agenda/abc.ics") == "/agenda/***"
    assert re.sub(motif, remplacement, "/agenda/abc.ics?x=1") == "/agenda/***?x=1"
    for adresse in ("/planif", "/api/agenda", "/agenda"):
        assert re.sub(motif, remplacement, adresse) == adresse
    assert "{$BASE_URL} {" in caddyfile and "reverse_proxy app:8000" in caddyfile
