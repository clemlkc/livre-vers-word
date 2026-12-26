"""Compare les versions d'une même page et isole les passages qui diffèrent, à la façon de git."""

import difflib
import hashlib
import json
import re
from collections import defaultdict
from functools import lru_cache

# Les marques de titre (« # ») sont invisibles pour l'utilisateur : elles ne font pas un conflit.
JETON = re.compile(r"\w+|[^\w\s]|\n\s*\n(?:#{1,3} )?")
MARQUE = re.compile(r"#{1,3} ")
# Différences d'écriture sans intérêt pour le lecteur.
EQUIVALENTS = str.maketrans({"’": "'", "‘": "'", "–": "-", "—": "-", "‐": "-"})


def decouper(texte):
    marque = MARQUE.match(texte)
    jetons = list(JETON.finditer(texte, marque.end() if marque else 0))
    cles = ["¶" if "\n" in j[0] else j[0].translate(EQUIVALENTS) for j in jetons]
    return jetons, cles


def correspondre(codes, position, fin):
    """Position de la première version -> position dans l'autre, au plus tôt ou au plus tard."""
    candidats = []
    for op, i1, i2, j1, j2 in codes:
        if i1 <= position <= i2:
            if op == "equal":
                candidats.append(j1 + position - i1)
            else:
                candidats += [j1] * (position == i1) + [j2] * (position == i2)
    return max(candidats) if fin else min(candidats)


@lru_cache(maxsize=2000)
def comparer(textes):
    """Tuple de textes -> suite de morceaux : du texte commun, ou une liste de variantes.

    Une variante : {"texte", "versions"} où `versions` donne le rang des textes qui la portent.
    """
    decoupes = [decouper(t) for t in textes]
    base = decoupes[0][1]
    if not base:
        return []
    tous_codes = [
        difflib.SequenceMatcher(None, base, cles, autojunk=False).get_opcodes() or [("equal", 0, 0, 0, 0)]
        for _, cles in decoupes
    ]
    zones = []
    for i1, i2 in sorted((c[1], c[2]) for codes in tous_codes for c in codes if c[0] != "equal"):
        # Deux différences séparées par un ou deux mots se jugent mieux ensemble.
        if zones and i1 - zones[-1][1] <= 2:
            zones[-1][1] = max(zones[-1][1], i2)
        else:
            zones.append([i1, i2])

    def bornes(v, a, b):
        """Caractères entre les jetons a et b, espaces compris."""
        jetons, texte = decoupes[v][0], textes[v]
        return (jetons[a - 1].end() if a else 0), (jetons[b].start() if b < len(jetons) else len(texte))

    morceaux, curseur = [], 0
    for a, b in zones:
        variantes = {}
        for v, codes in enumerate(tous_codes):
            va, vb = correspondre(codes, a, False), correspondre(codes, b, True)
            debut, fin = bornes(v, va, vb)
            cle = tuple(decoupes[v][1][va:vb])
            variantes.setdefault(cle, {"texte": textes[v][debut:fin], "versions": []})["versions"].append(v)
        debut, fin = bornes(0, a, b)
        morceaux += [textes[0][curseur:debut], list(variantes.values())]
        curseur = fin
    morceaux.append(textes[0][curseur:])
    return [m for m in morceaux if m]


def a_comparer(groupe, tranchees):
    """Versions encore à départager, la version retenue en tête ; vide s'il n'y a rien à trancher."""
    retenue = groupe.page
    autres = [
        p for p in groupe.versions[1:]
        if p.id not in tranchees
        # Une page gênée ou mal cadrée diffère à chaque ligne : elle n'apprend rien sur le texte.
        and (not p.reprendre or retenue.reprendre) and not p.coupee
        # Une page reprise remplace l'ancienne, elle n'est pas à comparer avec elle.
        and (p.reprise_de or not retenue.reprise_de)
    ]
    return [retenue, *autres] if autres else []


def morceaux_de(groupe, tranchees):
    """(versions, morceaux) ou (versions, []) si les textes concordent."""
    versions = a_comparer(groupe, tranchees)
    if not versions:
        return [], []
    morceaux = comparer(tuple(p.texte for p in versions))
    return versions, morceaux if any(isinstance(m, list) for m in morceaux) else []


def signature(versions, morceaux):
    contenu = json.dumps([[p.id for p in versions], morceaux], ensure_ascii=False)
    return hashlib.sha1(contenu.encode()).hexdigest()[:16]


def appliquer(morceaux, choix):
    """Texte obtenu en prenant, pour chaque conflit, la variante de rang `choix[i]`."""
    choix = iter(choix)
    texte = "".join(m if isinstance(m, str) else m[next(choix)]["texte"] for m in morceaux)
    return re.sub(r"[ \t]{2,}", " ", texte).strip()


def memes_numeros(groupes, distinctes):
    """Pages différentes qui portent le même numéro, sauf celles déjà déclarées distinctes."""
    par_numero = defaultdict(list)
    for g in groupes:
        if g.numero is not None and not g.deduit:
            par_numero[g.numero].append(g)
    return [
        ensemble for ensemble in par_numero.values()
        if len(ensemble) > 1 and any(g.page.id not in distinctes for g in ensemble[1:])
        and any(g.page.id not in distinctes for g in ensemble)
    ]
