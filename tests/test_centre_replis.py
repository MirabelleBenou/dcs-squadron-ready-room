"""Lot « Les boîtes repliables du Centre » : le motif de repli de Mission Plan au Centre de Commandement,
contrôlé sur le texte de `app/static/{app.js,index.html,styles.css}`, hors ligne -- ni base, ni réseau.
Le comportement (le clic, le focus, l'état gardé, l'icône, la langue) se prouve à l'écran, non ici.

1. `test_cles_des_replis_fr_en` -- les trente clés du lot, chacune une fois en français et une fois en anglais.
2. `test_droits_dix_entetes_replies` -- les onze blocs de l'écran Droits (rr-v1.3.0+61 : `blk-agent`, « Piloter l'agent ») : un bouton d'en-tête `.ui-fold-head`
   (`data-fold`, `aria-expanded="false"`, `aria-controls`) et un corps `hidden`.
3. `test_stockage_une_cle` -- une seule clé de stockage pour le Centre : `rr_cc_folds_v1`.
4. `test_relances_ancien_repli_retire` -- l'ancien repli des relances n'a laissé aucune trace.
5. `test_boites_fixes_sans_repli` -- l'Escadre, les deux formulaires de création et les référentiels ne se replient pas.
6. `test_icones_de_mission_plan` -- les deux icônes de « Tout replier / Tout déplier » sont celles de Mission Plan.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
APP_JS = (STATIC / "app.js").read_text(encoding="utf-8")
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")
STYLES = (STATIC / "styles.css").read_text(encoding="utf-8")

CLES = (
    "cc_fold_all", "cc_unfold_all", "cc_sum_aucun", "cc_sum_retard_aucun", "cc_sum_dest", "cc_sum_role",
    "cc_sum_unset", "cc_sum_sqn", "cc_sum_sans_chef", "cc_sum_roles", "cc_sum_comptes", "cc_sum_invites",
    "cc_sum_attrib", "cc_sum_archives", "cc_sum_sav_last", "cc_sum_sav_none", "cc_sum_auto_on",
    "cc_sum_auto_off", "cc_sum_auto_echec", "cc_sum_jeton", "cc_sum_jeton_aucun", "cc_sum_envoi",
    "cc_sum_jr", "cc_sum_fond", "cc_sum_nommes", "cc_sum_reg", "cc_sum_reg_rempli", "cc_sum_discord_refus",
    "cc_sum_dos", "cc_sum_dos_absent",
)

DROITS = (
    "blk-role", "blk-cmd", "blk-plan", "blk-conn", "blk-invites",
    "blk-debrief", "blk-agent", "blk-relances", "blk-amis", "blk-droits", "blk-ref",
)

# Les boîtes qui se replient (la table du cadrage) : les onze de Droits et les dix autres, posées par app.js.
REPLIABLES = set(DROITS) | {
    "cc-mbr-relances", "cc-mbr-acces", "cc-arch-mbr", "cc-arch-sav", "cc-arch-journal",
    "cc-cfg-adm", "cc-cfg-dos",
    # Lot « Une boîte par groupe » : les réglages du serveur, une boîte par groupe.
    "cc-cfg-g-fuseau", "cc-cfg-g-recit", "cc-cfg-g-digest", "cc-cfg-g-reponses", "cc-cfg-g-tuiles", "cc-cfg-g-suites",
    # Lot « Les ordres à l'agent » : la boîte de l'agent quitte Archives pour l'écran « Serveur DCS », en quatre boîtes.
    "cc-srv-jeton", "cc-srv-ordres", "cc-srv-version", "cc-srv-recus",
    # Lot « Le diagnostic de l'agent » : la boîte des rapports.
    "cc-srv-diag",
}

# Les deux icônes de Mission Plan (dcs-mission-plan, `ui_block.py`, `UIFA_SVG`), au caractère près.
ICONE_REPLIER = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="7 4 12 9 17 4"/><polyline points="7 20 12 15 17 20"/></svg>'
ICONE_DEPLIER = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="7 9 12 4 17 9"/><polyline points="7 15 12 20 17 15"/></svg>'


def _balise(motif: str) -> str:
    m = re.search(motif, INDEX)
    assert m, motif
    return m.group(0)


def test_cles_des_replis_fr_en():
    assert len(CLES) == 30 and len(set(CLES)) == 30
    for cle in CLES:
        # La clé figure deux fois en tête de ligne : le dictionnaire français, puis l'anglais.
        assert len(re.findall(rf'^\s+{cle}:"', APP_JS, re.M)) == 2, cle


def test_droits_dix_entetes_replies():
    for ident in DROITS:
        tete = _balise(r'<button\b[^>]*\bdata-fold="%s"[^>]*>' % re.escape(ident))
        assert re.search(r'\bclass="ui-fold-head"', tete), ident
        assert 'aria-expanded="false"' in tete, ident
        assert 'aria-controls="%s-corps"' % ident in tete, ident
        # Le bouton est dans le `<h3 class="cc-sub ui-fa-box">` : `uiFoldAllHost` et la règle `.cc-sub>.ui-fold-head` en dépendent.
        assert re.search(r'<h3\b[^>]*\bclass="cc-sub ui-fa-box"[^>]*>\s*<button\b[^>]*\bdata-fold="%s"' % re.escape(ident), INDEX), ident
        corps = _balise(r'<div\b[^>]*\bid="%s-corps"[^>]*>' % re.escape(ident))
        assert re.search(r"\shidden(?=[\s>])", corps), ident
    # Ni plus ni moins de onze en-têtes dans la page : les autres boîtes sont posées par app.js.
    assert INDEX.count("data-fold=") == len(DROITS)


def test_stockage_une_cle():
    assert "rr_cc_folds_v1" in APP_JS
    assert set(re.findall(r"[\w-]*_folds_v1", APP_JS)) == {"rr_cc_folds_v1"}


def test_serveur_ordre_des_boites():
    # Lot « L'état du serveur DCS » : le panneau Instances, puis Ordres, Jeton, Version, Fichiers reçus, à tous les paliers.
    # Lot « Le diagnostic de l'agent » : les Rapports juste après les Ordres.
    assert INDEX.index('id="cc-srv-inst"') < INDEX.index('id="cc-srv-fiche"') < INDEX.index('id="cc-srv-agent"')
    rendu = APP_JS.split("function commandAgentHtml(){", 1)[1].split("\nfunction ", 1)[0].rsplit("return (ordres ?", 1)[1]
    assert re.findall(r'id="(cc-srv-\w+)"', rendu) == ["cc-srv-ordres", "cc-srv-jeton", "cc-srv-version", "cc-srv-recus"]
    assert rendu.index('id="cc-srv-ordres"') < rendu.index("+ diag") < rendu.index('id="cc-srv-jeton"')


def test_relances_ancien_repli_retire():
    for ancien in ("cc-relances-titre", "relances-plier", "commandRelancesOuvert", "cc-relances-liste"):
        assert ancien not in APP_JS, ancien
        assert ancien not in STYLES, ancien


class _Sondeur(HTMLParser):
    """Relève les `data-fold` posés dans le sous-arbre d'un élément d'identifiant donné."""

    def __init__(self, idents):
        super().__init__()
        self.idents = set(idents)
        self.pile = []      # (balise, ouvre-un-sous-arbre-surveillé)
        self.surveille = 0
        self.trouves = []

    def _releve(self, tag, attrs, ouvre):
        if (self.surveille or ouvre) and "data-fold" in dict(attrs):
            self.trouves.append((tag, dict(attrs).get("id"), dict(attrs)["data-fold"]))

    def handle_starttag(self, tag, attrs):
        ouvre = dict(attrs).get("id") in self.idents
        if tag not in ("br", "img", "input", "hr", "meta", "link"):   # les éléments vides n'ont pas de fermeture
            self.pile.append((tag, ouvre))
            self.surveille += ouvre
        self._releve(tag, attrs, ouvre)

    def handle_startendtag(self, tag, attrs):   # `<tag … />` : ni ouverture ni fermeture à suivre
        self._releve(tag, attrs, dict(attrs).get("id") in self.idents)

    def handle_endtag(self, tag):
        while self.pile:
            ouvert, ouvre = self.pile.pop()
            self.surveille -= ouvre
            if ouvert == tag:
                break


def _corps_de_fonction(nom: str) -> str:
    debut = APP_JS.index(f"function {nom}(")
    fin = APP_JS.find("\nfunction ", debut + 1)
    return APP_JS[debut:fin if fin != -1 else len(APP_JS)]


def test_boites_fixes_sans_repli():
    fixes = ("cc-esc-fiche", "cc-sqn-create", "cc-camp-create", "cc-ref-blocs")
    # Dans index.html : aucun `data-fold` sur ces éléments ni dans leur sous-arbre.
    sonde = _Sondeur(fixes)
    sonde.feed(INDEX)
    assert sonde.trouves == []
    # Dans app.js : les gabarits qui les écrivent ne posent aucune boîte repliable...
    for nom in ("renderCommandEscadre", "renderCommandSquadronsCreate", "renderCommandCampaignsForm", "renderCommandRef", "renderCommandRefBlocs"):
        corps = _corps_de_fonction(nom)
        assert "data-fold" not in corps and "ccFoldBox(" not in corps, nom
    # ... et les seules boîtes que app.js pose sont celles de la table du lot.
    posees = set(re.findall(r'ccFoldBox\("([a-z-]+)"', APP_JS))
    assert posees == REPLIABLES - set(DROITS)
    assert not (posees & set(fixes))


def test_icones_de_mission_plan():
    m = re.search(r"const UIFA_SVG = \{\s*fold: '(.*?)',\s*unfold: '(.*?)'\s*\};", APP_JS, re.S)
    assert m
    assert m.group(1) == ICONE_REPLIER
    assert m.group(2) == ICONE_DEPLIER
