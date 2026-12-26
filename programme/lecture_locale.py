"""Lecture gratuite et hors ligne d'une page imprimée, sous Windows, Mac ou Linux.

RapidOCR rend des lignes isolées avec leur position. Ce module en refait des pages :
il écarte la page voisine, redresse le texte, repère titres et paragraphes, recolle les mots.

Balises produites : « # » chapitre, « ## » sous-titre de chapitre, « ### » intertitre,
« * * * » séparation, paragraphes séparés par une ligne vide.
"""

import difflib
import re
import threading
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

import cv2
import numpy as np
from spellchecker import SpellChecker

MOTS_TITRE = (
    "prologue|épilogue|préface|postface|avant-propos|introduction|conclusion|préambule|"
    "remerciements|annexes?|bibliographie|chapitre|partie|livre|tome|"
    "foreword|preface|epilogue|chapter|part|book|acknowledg?ments"
)
ORDINAL = r"(\d{1,3}|[IVXLC]{1,7}|premier|première|deuxième|second|seconde|troisième|un|deux|trois|one|two|three)"
TITRE = re.compile(
    rf"^(({MOTS_TITRE})|({MOTS_TITRE})\s+{ORDINAL}\b.{{0,60}}|{ORDINAL}\s+partie|\d{{1,3}}\.?|[IVXLC]{{1,7}}\.?)$",
    re.IGNORECASE,
)


@dataclass
class Ligne:
    texte: str
    gauche: float  # pixels
    droite: float
    y_gauche: float
    y_droite: float
    hauteur: float
    confiance: float = 1.0  # donnée par la lecture, de 0 à 1
    trait: float = 0.0  # épaisseur des lettres, en pixels ; 0 si elle n'a pas été mesurée

    @property
    def y(self):
        return (self.y_gauche + self.y_droite) / 2


@dataclass
class Colonne:
    rangees: list  # listes de Ligne : une rangée peut être lue en plusieurs morceaux
    coupee: bool  # le texte bute sur le bord de l'image
    incomplete: bool = False  # la lecture a rendu moins de lignes que le repérage


@dataclass
class PageLue:
    numero: str
    texte: str
    suite: bool  # le début continue le dernier paragraphe de la page précédente
    remarques: list
    suspects: list  # mots à vérifier
    passages: list  # bouts de texte lus avec peu de certitude
    reprendre: list  # raisons de photographier la page à nouveau


# --------------------------------------------------------------------------
# Lecture des lignes
# --------------------------------------------------------------------------

EXPOSANTS = "⁰¹²³⁴⁵⁶⁷⁸⁹"
# Les lignes se repèrent aussi bien sur une image réduite, bien plus vite ; elles sont ensuite
# lues sur l'image d'origine.
COTE_DETECTION = 1280
PROCESSEURS = -1  # cœurs utilisés par chaque lecture ; -1 : tous


class _Local(threading.local):
    """État propre à chaque fil d'exécution."""
    def __init__(self):
        self.boites, self.couchee = None, False  # résultat de la dernière détection


_local = _Local()


def moteur():
    """Un moteur par fil d'exécution : RapidOCR n'est pas prévu pour être partagé."""
    if not hasattr(_local, "moteur"):
        from rapidocr import RapidOCR

        _local.moteur = RapidOCR(params={
            "Global.use_cls": False, "Global.log_level": "error", "Global.max_side_len": 6000,
            "Det.limit_type": "max", "Det.limit_side_len": COTE_DETECTION,
            "EngineConfig.onnxruntime.intra_op_num_threads": PROCESSEURS,
        })
    return _local.moteur


def encre_ligne(image, boite):
    """Une ligne redressée, haute de 64 pixels, en blanc sur noir ; None si elle est trop courte."""
    haut = float(np.hypot(*(boite[3] - boite[0])))
    large = float(np.hypot(*(boite[1] - boite[0])))
    H, W = 64, int(64 * large / max(haut, 1))
    if W < H:
        return None
    M = cv2.getPerspectiveTransform(np.float32(boite), np.float32([[0, 0], [W, 0], [W, H], [0, H]]))
    gris = cv2.cvtColor(cv2.warpPerspective(image, M, (W, H), flags=cv2.INTER_CUBIC), cv2.COLOR_BGR2GRAY)
    fond = cv2.GaussianBlur(cv2.dilate(gris, np.ones((15, 15), np.uint8)), (0, 0), 12)
    gris = cv2.divide(gris, fond, scale=255)
    _, encre = cv2.threshold(gris, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    return encre


def epaisseur(encre, hauteur):
    """Épaisseur moyenne des traits, en pixels de l'image : elle trahit les caractères gras."""
    contour = cv2.countNonZero(cv2.morphologyEx(encre, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)))
    return round(2 * cv2.countNonZero(encre) / max(1, contour) * 2 * hauteur / len(encre), 2)


def signes_sureleves(encre):
    """Abscisses (0 à 1) des petits signes surélevés d'une ligne, comme un appel de note."""
    H, W = encre.shape
    _, _, formes, _ = cv2.connectedComponentsWithStats(encre, connectivity=8)
    formes = [f for f in formes[1:] if f[4] > 12]
    lettres = np.array([f for f in formes if f[3] > 0.22 * H])
    if len(lettres) < 6:
        return []
    corps = float(np.median(lettres[:, 3]))
    centres = lettres[:, 0] + lettres[:, 2] / 2
    trouves = []
    for x, y, l, h, _ in formes:
        voisines = lettres[np.argsort(abs(centres - x - l / 2))[:9]]
        ligne = float(np.median(voisines[:, 1] + voisines[:, 3]))
        dessus = float(np.median(voisines[:, 1]))
        bas = y + h
        if not (0.48 * corps < h < 1.15 * corps and l < 1.1 * corps):
            continue  # une apostrophe est plus petite, une lettre plus grande
        if bas > ligne - 0.3 * corps or y > dessus - 0.12 * corps:
            continue
        if encre[int(bas) + 2:int(ligne) + 2, x:x + l].any():
            continue  # un accent ou un point a sa lettre en dessous
        trouves.append((x + l / 2) / W)
    return trouves


def retirer_sureleves(texte, places, sureleves):
    """Retire du texte lu les appels de note vus sur l'image ; `places` : abscisse de chaque signe."""
    if not sureleves or len(places) != len(texte.replace(" ", "")):
        return texte
    rangs = [i for i, c in enumerate(texte) if c != " "]
    pas = float(np.median(np.diff(places))) if len(places) > 1 else 0.02
    retires = set()
    for x in sureleves:
        proches = [k for k in np.argsort(abs(np.array(places) - x))[:4] if abs(places[k] - x) < 1.8 * pas]
        # Le signe vu est une apostrophe ou un degré (« l'11 novembre », « nº 12 »), pas un renvoi.
        if any(texte[rangs[k]] in "'’‘\"“”°ºª*" for k in proches if abs(places[k] - x) < 1.3 * pas):
            continue
        for k in proches:
            i = rangs[k]
            avant, c = texte[:i].rstrip(), texte[i]
            isole = c.isalpha() and avant[-1:] in tuple(".,;:!?…»") and texte[i + 1:i + 2] in ("", " ")
            if i in retires:
                break
            # « 1er », « 5e » : le signe surélevé est la lettre, le chiffre reste. De même quand la
            # lettre n'a pas été lue (« le 1 juin ») : un chiffre détaché doit être juste à cet endroit.
            if c.isdigit() and (
                texte[i + 1:i + 2].isalpha()
                or (texte[i - 1:i] == " " and abs(places[k] - x) > 0.6 * pas)
            ):
                break
            if c.isdigit() or c in EXPOSANTS or isole:
                if re.search(r"(?<![^\W_])[ckdm]?m$", avant) and c in "23²³":
                    texte = texte[:i] + "²³"[c in "3³"] + texte[i + 1:]
                elif avant:
                    retires.add(i)
                break
    return re.sub(r"\s+", " ", "".join(c for i, c in enumerate(texte) if i not in retires)).strip()


def lire_lignes(image, avec_texte=True):
    _local.boites, _local.couchee = None, False
    r = moteur()(
        image, use_det=True, use_cls=False, use_rec=avec_texte,
        return_word_box=avec_texte, return_single_char_box=avec_texte,
    )
    if r is None or r.boxes is None:
        return []
    textes = r.txts if avec_texte else ["x"] * len(r.boxes)
    boites = np.asarray(r.boxes, dtype=float)
    # Direction du grand côté de chaque ligne : l'ordre des coins trompe quand la page penche.
    dessus, cote = boites[:, 1] - boites[:, 0], boites[:, 3] - boites[:, 0]
    dessus_plus_long = np.hypot(*dessus.T) >= np.hypot(*cote.T)
    dx, dy = np.abs(np.where(dessus_plus_long[:, None], dessus, cote)).sum(axis=0)
    _local.couchee = bool(dy > dx)
    _local.boites = boites
    lignes = []
    scores = r.scores if avec_texte else [1.0] * len(r.boxes)
    signes = (r.word_results if avec_texte else None) or [()] * len(r.boxes)
    for boite, texte, score, mots in zip(boites, textes, scores, signes):
        hg, hd, bd, bg = boite
        trait = 0.0
        if mots:
            sens = (hd - hg) / max(1.0, float(np.hypot(*(hd - hg))) ** 2)
            places = [float((np.mean(m[2], axis=0) - hg) @ sens) for m in mots]
            encre = encre_ligne(image, boite)
            if encre is not None:
                trait = epaisseur(encre, float(np.hypot(*(bg - hg))))
                texte = retirer_sureleves(texte, places, signes_sureleves(encre))
        if texte.strip():
            lignes.append(Ligne(
                texte.strip(),
                gauche=float(hg[0] + bg[0]) / 2, droite=float(hd[0] + bd[0]) / 2,
                y_gauche=float(hg[1] + bg[1]) / 2, y_droite=float(hd[1] + bd[1]) / 2,
                hauteur=float(np.hypot(*(np.array(bg) - np.array(hg)))),
                confiance=round(float(score), 3), trait=trait,
            ))
    return lignes


def ecart_horizontal(a, b):
    return max(a.gauche, b.gauche) - min(a.droite, b.droite)


def meme_rangee(a, b):
    """Vrai si les deux morceaux se suivent sur une même ligne de texte."""
    if a.gauche > b.gauche:
        a, b = b, a
    return ecart_horizontal(a, b) > -0.5 * a.hauteur and abs(a.y_droite - b.y_gauche) < 0.5 * a.hauteur


def regrouper(lignes, largeur):
    """Sépare les pages visibles : deux lignes proches et superposées sont sur la même page."""
    groupe = list(range(len(lignes)))
    h = float(np.median([l.hauteur for l in lignes])) if lignes else 0

    def racine(i):
        while groupe[i] != i:
            i = groupe[i]
        return i

    def superposees(a, b, distance):
        etroite = min(a.droite - a.gauche, b.droite - b.gauche)
        return -ecart_horizontal(a, b) > 0.5 * etroite and abs(a.y - b.y) < distance * h

    for i, a in enumerate(lignes):
        for j, b in enumerate(lignes[:i]):
            if superposees(a, b, 6):
                groupe[racine(i)] = racine(j)
    paquets = {}
    for i, ligne in enumerate(lignes):
        paquets.setdefault(racine(i), []).append(ligne)

    # Mot isolé, titre ou numéro éloigné du texte : on les rend à la page dont ils dépendent.
    grands = [p for p in paquets.values() if len(p) >= 5] or list(paquets.values())
    corps = [list(g) for g in grands]
    for petit in paquets.values():
        if any(petit is g for g in grands):
            continue
        for ligne in petit:
            for g, reference in zip(grands, corps):
                if any(
                    superposees(ligne, l, 18)
                    or (meme_rangee(ligne, l) and ecart_horizontal(ligne, l) < 2 * l.hauteur)
                    for l in reference
                ):
                    g.append(ligne)
                    break

    colonnes = []
    for paquet in grands:
        bord = 0.008 * largeur
        au_bord = [l.gauche < bord or l.droite > largeur - bord for l in paquet]
        colonnes.append(Colonne(ranger(paquet), sum(au_bord) > 0.25 * len(paquet)))
    return sorted(colonnes, key=lambda c: np.median([r[0].gauche for r in c.rangees]))


def ranger(lignes):
    pentes = [
        (l.y_droite - l.y_gauche) / (l.droite - l.gauche)
        for l in lignes if l.droite - l.gauche > 8 * l.hauteur
    ]
    pente = float(np.median(pentes)) if pentes else 0.0
    rangees = []
    for ligne in sorted(lignes, key=lambda l: l.y_gauche - pente * l.gauche):
        if rangees and any(meme_rangee(ligne, l) for l in rangees[-1]):
            rangees[-1].append(ligne)
            rangees[-1].sort(key=lambda l: l.gauche)
        else:
            rangees.append([ligne])
    return rangees


def etendue(colonne):
    return sum(l.droite - l.gauche for r in colonne.rangees for l in r)


def pages_utiles(colonnes):
    """Pages entières de l'image ; à défaut, la plus fournie même coupée."""
    if not colonnes:
        return []
    principale = max(colonnes, key=etendue)
    entieres = [c for c in colonnes if not c.coupee and etendue(c) > 0.3 * etendue(principale)]
    return entieres or [principale]


def reperer_pages(image, avec_texte):
    return pages_utiles(regrouper(lire_lignes(image, avec_texte), image.shape[1]))


def page_coupee(image):
    pages = reperer_pages(image, avec_texte=False)
    return bool(pages) and all(p.coupee for p in pages)


def redresser(image, colonne):
    """Isole une page, remet ses lignes à l'horizontale et l'agrandit."""
    lignes = [l for r in colonne.rangees for l in r]
    h = float(np.median([l.hauteur for l in lignes]))
    marge = float(np.median([l.gauche for l in lignes]))
    longues = [l for l in lignes if l.droite - l.gauche > 8 * h]
    if len(longues) < 3:
        return image
    # Page bombée : la pente change du haut vers le bas.
    pentes = [(l.y_droite - l.y_gauche) / (l.droite - l.gauche) for l in longues]
    pente = np.polyfit([l.y_gauche for l in longues], pentes, 1 if len(longues) > 5 else 0)

    x0 = max(0, min(l.gauche for l in lignes) - h)
    x1 = min(image.shape[1], max(l.droite for l in lignes) + h)
    y0 = min(l.y_gauche for l in lignes) - 2 * h
    y1 = max(l.y_gauche for l in lignes) + 2 * h
    zoom = float(np.clip(48 / h, 0.4, 2))  # 48 pixels : la hauteur de ligne attendue par le lecteur
    x, y = np.meshgrid(np.arange(x0, x1, 1 / zoom), np.arange(y0, y1, 1 / zoom))
    source_y = y + np.polyval(pente, y) * (x - marge)
    return cv2.remap(
        image, x.astype(np.float32), source_y.astype(np.float32),
        cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE,
    )


def aplanir(image, h):
    """Corrige le bombement du papier : les lignes courbes redeviennent droites.

    On découpe la page en bandes verticales et on mesure de combien l'encre se décale en
    hauteur d'une bande à la suivante ; un polynôme lisse ces mesures sur toute la page.
    """
    gris = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    haut, large = gris.shape
    encre = cv2.morphologyEx(gris, cv2.MORPH_BLACKHAT, np.ones((15, 15), np.uint8)).astype(np.float32)
    n = 14
    bords = np.linspace(0, large, n + 1).astype(int)
    profils = [
        cv2.GaussianBlur(encre[:, a:b].mean(axis=1, keepdims=True), (1, 7), 2)[:, 0]
        for a, b in zip(bords, bords[1:])
    ]
    fenetre, maxi = int(5 * h), max(2, int(0.35 * h))
    mesures = []  # x, y, décalage par pixel, confiance
    for k in range(n - 1):
        for y0 in range(maxi, haut - fenetre - maxi, max(1, int(1.5 * h))):
            a = profils[k][y0:y0 + fenetre]
            a = a - a.mean()
            scores = []
            for d in range(-maxi, maxi + 1):
                b = profils[k + 1][y0 + d:y0 + d + fenetre]
                b = b - b.mean()
                scores.append(float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-6)))
            i = int(np.argmax(scores))
            if scores[i] > 0.6 and 0 < i < len(scores) - 1:
                g, c, d = scores[i - 1:i + 2]
                fin = 0.5 * (g - d) / (g - 2 * c + d) if g - 2 * c + d else 0
                pas = (bords[k + 2] - bords[k]) / 2
                mesures.append((bords[k + 1] / large, (y0 + fenetre / 2) / haut, (i - maxi + fin) / pas, scores[i]))
    if len(mesures) < 30:
        return image

    x, y, pente, poids = np.array(mesures).T
    termes = [(i, j) for i in range(3) for j in range(3)]
    A = np.stack([x**i * y**j for i, j in termes], axis=1)
    garde = np.ones(len(x), bool)
    for _ in range(3):  # on écarte les mesures aberrantes
        w = poids[garde]
        coefs, *_ = np.linalg.lstsq(A[garde] * w[:, None], pente[garde] * w, rcond=None)
        residu = np.abs(A @ coefs - pente)
        garde = residu <= max(3 * np.median(residu), 1e-4)

    X, Y = np.meshgrid(np.arange(large, dtype=np.float32), np.arange(haut, dtype=np.float32))
    u, v = X / large, Y / haut
    deplacement = sum(c * u ** (i + 1) / (i + 1) * v**j for c, (i, j) in zip(coefs, termes)) * large
    return cv2.remap(
        image, X, (Y + deplacement).astype(np.float32),
        cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE,
    )


def assurance(image, boites, retournees=False):
    """Confiance moyenne de la lecture sur les trois plus longues lignes, dans un sens ou l'autre."""
    longueurs = np.hypot(*(boites[:, 1] - boites[:, 0]).T)
    scores = []
    for b in boites[np.argsort(-longueurs)[:3]]:
        l, h = np.hypot(*(b[1] - b[0])), np.hypot(*(b[3] - b[0]))
        large = max(48, int(48 * l / max(h, 1)))
        M = cv2.getPerspectiveTransform(np.float32(b), np.float32([[0, 0], [large, 0], [large, 48], [0, 48]]))
        ligne = cv2.warpPerspective(image, M, (large, 48), flags=cv2.INTER_AREA, borderValue=(255, 255, 255))
        if retournees:
            ligne = cv2.rotate(ligne, cv2.ROTATE_180)
        r = moteur()(ligne, use_det=False, use_cls=False, use_rec=True)
        scores.append(float(r.scores[0]) if r is not None and r.scores else 0.0)
    return float(np.mean(scores)) if scores else 0.0


def mettre_a_l_endroit(image):
    """(image droite, tournée ou non, pages repérées).

    Le sens se décide sur trois lignes : relire toute la page dans chaque sens prendrait
    jusqu'à cinq fois plus de temps.
    """
    pages, tournee = reperer_pages(image, avec_texte=False), False
    if _local.couchee:
        image, tournee = cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE), True
        pages = reperer_pages(image, avec_texte=False)
    if _local.boites is None:
        return image, tournee, pages
    droit = assurance(image, _local.boites)
    if droit < 0.9 and assurance(image, _local.boites, retournees=True) > droit + 0.05:
        image, tournee = cv2.rotate(image, cv2.ROTATE_180), True
        pages = reperer_pages(image, avec_texte=False)
    return image, tournee, pages


def analyser(image, reperees=None):
    """Pages lisibles de l'image, chacune lue une fois redressée."""
    pages = []
    if reperees is None:
        reperees = reperer_pages(image, avec_texte=False)
    for reperee in reperees:
        droite = redresser(image, reperee)
        for _ in range(2):
            droite = aplanir(droite, 40)
        lignes = lire_lignes(droite)
        if not lignes:
            continue
        # L'image ne contient plus que cette page : tout ce qui est à l'aplomb du texte en fait
        # partie, même loin au-dessus ou en dessous. Le reste est un bout de la page voisine.
        corps = max(regrouper(lignes, droite.shape[1]), key=etendue)
        gauche = min(l.gauche for r in corps.rangees for l in r)
        fin = max(l.droite for r in corps.rangees for l in r)
        dedans = [
            l for l in lignes
            if min(l.droite, fin) - max(l.gauche, gauche) > 0.5 * (l.droite - l.gauche)
        ]
        rangees = ranger(dedans)
        pages.append(Colonne(rangees, reperee.coupee, len(rangees) < len(reperee.rangees) - 1))
    return pages


# --------------------------------------------------------------------------
# Mots
# --------------------------------------------------------------------------

@lru_cache(maxsize=6)
def dictionnaire(langue):
    try:
        return SpellChecker(language=langue)
    except ValueError:
        return None


@lru_cache(maxsize=50000)
def est_un_mot(mot, langue):
    d = dictionnaire(langue)
    return d is None or bool(d.known([mot.lower().replace("œ", "oe"), mot.lower()]))


def joindre(debut, suite, langue):
    """Accole deux morceaux de paragraphe en recollant le mot coupé."""
    fin = re.search(r"(\w+)[-‐]$", debut[-60:])
    tete = re.match(r"\w+", suite)
    if not fin or not tete:
        return f"{debut} {suite}"
    a, b = fin[1], tete[0]
    # « fai-/sait » perd son trait d'union ; « peut-/être » et « Paul-/Marie » le gardent.
    compose = not est_un_mot(a + b, langue) and est_un_mot(a, langue) and est_un_mot(b, langue)
    if b[0].isupper() or compose:
        return debut + suite
    return debut[:-1] + suite


def mots_suspects(texte, langue):
    """Mots absents du dictionnaire : souvent une lettre mal lue."""
    mots = [m for m in re.findall(r"(?<![\w-])[^\W\d_]{4,}(?![\w’-])", texte) if m.islower()]
    melanges = [
        m for m in re.findall(r"\b(?=\w*\d)(?=\w*[^\W\d_])\w{3,}\b", texte)
        if not re.fullmatch(r"\d+(er|re|e|ème|nd|nde|st|rd|th|s|h\d*|cm|mm|km|kg)", m)
    ]
    return sorted({m for m in mots if not est_un_mot(m, langue)} | set(melanges))


# Lettres que le lecteur prend l'une pour l'autre.
CONFUSIONS = {frozenset(p) for p in (
    "rt", "ft", "il", "lt", "ce", "co", "eo", "nu", "hb", "vy", "gq", "ij", "sf", "mn", "uv",
)}
CHIFFRES = {"0": "o", "1": "li", "5": "s", "6": "é", "8": "B"}
AVANT_NOMBRE = {"page", "pages", "tome", "vol", "art", "chap", "fig", "note", "notes", "livre", "acte", "route"}


def sans_accents(texte):
    return "".join(c for c in unicodedata.normalize("NFD", texte) if not unicodedata.combining(c))


def erreur_de_lecture(lu, mot):
    """Vrai si `lu` peut être `mot` mal lu. Une autre différence peut être un mot rare et juste."""
    if sans_accents(lu) == sans_accents(mot):
        # « parasités » et « parasites » existent tous deux : l'accent final change le sens.
        return bool(re.search("[éèêë](?=s?$)", lu)) == bool(re.search("[éèêë](?=s?$)", mot))
    if len(lu) < 6:
        return False
    i = next((k for k, (a, b) in enumerate(zip(lu, mot)) if a != b), min(len(lu), len(mot)))
    reste = len(lu) - i
    if len(lu) == len(mot):  # une lettre pour une autre ; la dernière porte souvent la conjugaison
        return lu[i + 1:] == mot[i + 1:] and reste > 1 and frozenset(lu[i] + mot[i]) in CONFUSIONS
    if len(lu) == len(mot) + 1:  # une lettre en trop, étroite ou doublée
        return lu[i + 1:] == mot[i:] and i > 1 and reste > 4 and (lu[i] in "iltrfj" or lu[i] == lu[i - 1])
    # Une lettre doublée lue une seule fois : « dificile ».
    return lu[i:] == mot[i + 1:] and i > 0 and mot[i] == mot[i - 1] and reste > 1


@lru_cache(maxsize=50000)
def correction_simple(lu, langue):
    """Le mot que le lecteur a mal lu, s'il n'y a pas de doute ; sinon None."""
    d = dictionnaire(langue)
    if d is None:
        return None
    if re.search(r"\d", lu):
        # Un appel de note collé au mot, ou un chiffre lu au milieu des lettres.
        base = re.fullmatch(r"([^\W\d_]{3,})\d{1,2}", lu)
        if base and base[1].islower() and base[1] not in AVANT_NOMBRE:
            return base[1] if d.word_usage_frequency(base[1].replace("œ", "oe")) > 1e-6 else None
        if not re.fullmatch(r"[^\W\d_]+\d[^\W\d_]+", lu) or not re.sub(r"\d", "", lu).islower():
            return None
        chiffre = re.search(r"\d", lu)[0]
        possibles = [m for c in CHIFFRES.get(chiffre, "") for m in [lu.replace(chiffre, c)] if est_un_mot(m, langue)]
        return possibles[0] if len(possibles) == 1 and len(lu) > 3 else None
    simple = lu.replace("œ", "oe")
    proches = d.known(d.edit_distance_1(simple))
    larges = {simple[:m.start()] + b + simple[m.end():] for a, b in (("rn", "m"), ("m", "rn"), ("ii", "u"), ("li", "h"))
              for m in re.finditer(a, simple)} if len(simple) > 4 else set()
    larges = d.known(larges)
    classes = sorted(((d.word_usage_frequency(m), m) for m in proches | larges), reverse=True)
    if not classes:
        return None
    frequence, mot = classes[0]
    seconde = classes[1][0] if len(classes) > 1 else 0
    if frequence < 1e-6 or frequence < 20 * seconde:
        return None
    if mot not in larges and not erreur_de_lecture(simple, mot):
        return None
    return mot.replace("oe", "œ", 1) if "œ" in lu else mot


def remplacer_mots(texte, corrections):
    for lu, mot in corrections:
        texte = re.sub(rf"(?<![^\W_]){re.escape(lu)}(?![^\W_])", mot, texte)
    return texte


def corriger_simples(texte, langue, justes=()):
    """Corrige les fautes de lecture évidentes : (texte, [[mot lu, mot corrigé]])."""
    suspects = set(mots_suspects(texte, langue))
    mots = list(re.finditer(r"[^\W_]+", texte))
    douteux = [m[0] in suspects for m in mots]
    faites, morceaux, fin = [], [], 0
    for i, m in enumerate(mots):
        if not douteux[i] or m[0].lower() in justes:
            continue
        # Plusieurs mots inconnus de suite : une citation étrangère, ou un passage illisible.
        if sum(douteux[max(0, i - 4):i + 5]) > 2:
            continue
        mot = correction_simple(m[0], langue)
        if mot:
            morceaux += [texte[fin:m.start()], mot]
            fin = m.end()
            if [m[0], mot] not in faites:
                faites.append([m[0], mot])
    return "".join(morceaux) + texte[fin:], faites


def typographie(texte, langue):
    texte = re.sub(r"['’]+", "’", texte).replace("...", "…").replace("—", "–")
    texte = re.sub(r"(?<=\w)\s*-\s*(?=«)", " – ", texte)
    texte = re.sub(r"(?<=\w)\s*–\s*(?=[\w«])", " – ", texte)
    texte = re.sub(r"(?<=\S) -(?=[ ,;.])", " –", texte)
    if langue == "fr":
        # Espaces insécables : la ponctuation ne passe pas seule à la ligne.
        texte = re.sub(r"«\s*", "«\u00a0", texte)
        texte = re.sub(r"\s*»", "\u00a0»", texte)
        texte = re.sub(r"(?<=[^\W_])\s*([;!?])", "\u00a0\\1", texte)
        texte = re.sub(r"(?<=[^\W\d_])\s*:(?=\s|$)", "\u00a0:", texte)
        texte = re.sub(r"(?<=»)\s*([;:!?])", "\u00a0\\1", texte)
    return texte


# --------------------------------------------------------------------------
# Titres et paragraphes
# --------------------------------------------------------------------------

ABREGES = r"(?<!\bart\.)(?<!\bchap\.)(?<!\bvol\.)(?<!\bfig\.)(?<!\bpage\.)(?<!\bpages\.)(?<!\btome\.)"


def sans_renvois(texte):
    """Retire les appels de note chiffrés (mot¹, mot.²), mais garde m², 1er et XXe.

    Les astérisques restent : `placer_notes` leur joint la note du bas de la page.
    """
    texte = re.sub(r"\b([IVXL]+[CDM]*)[ºᵒ°]", r"\1e", texte)
    texte = re.sub(rf"\s*\([{EXPOSANTS}\s]*\)", "", texte)
    texte = re.sub(rf"(?<![^\W_])([ckdm]?m)([²³])(?![{EXPOSANTS}])", r"\1<\2>", texte)
    texte = re.sub(rf"\s*(?<!<)[{EXPOSANTS}]+(?:\s*[,-]\s*[{EXPOSANTS}]+)*", "", texte)
    texte = re.sub(r"<([²³])>", r"\1", texte)
    texte = re.sub(r"(?<=[^\d\s])\s?ª", "", texte)  # « ² » mal lu ; « 1ª » reste
    # L'exposant est parfois lu comme un chiffre ordinaire, collé au mot ou à sa ponctuation.
    texte = re.sub(r"\b([^\W\d_]{3,}[a-zà-öø-ÿœ])\d{1,3}\b", r"\1", texte)
    return re.sub(rf"(?<=[a-zà-öø-ÿœ]{{3}}[.,;:!?…»]){ABREGES}\d{{1,3}}(?=\s|$)", "", texte)


def texte_rangee(rangee):
    # Le lecteur rend parfois « II » par le caractère unique « Ⅱ ».
    texte = sans_renvois(re.sub("[∗⁎✱]", "*", " ".join(l.texte for l in rangee)).replace("ⅡI", "II"))
    return "".join(
        x if x in "²³" else unicodedata.normalize("NFKC", x) for x in re.split("([²³])", texte)
    ).strip()


def retraits(rangees, h):
    """Décalage de chaque rangée par rapport à la marge, en hauteurs de ligne."""
    x = np.array([r[0].gauche for r in rangees])
    y = np.array([r[0].y_gauche for r in rangees])
    if len(x) < 6:
        return (x - x.min()) / h
    # La marge est une courbe, ajustée sans les alinéas ni les titres.
    garde = x < np.median(x) + 2 * h
    y = (y - y.mean()) / (np.ptp(y) or 1)
    for _ in range(4):
        courbe = np.polyval(np.polyfit(y[garde], x[garde], 2), y)
        nouvelle = np.abs(x - courbe) < 0.4 * h
        if nouvelle.sum() < 5:
            break
        garde = nouvelle
    return (x - courbe) / h


class Mesures:
    """Position de chaque rangée : retrait, centrage, écart avec la suivante."""

    def __init__(self, rangees):
        self.textes = [texte_rangee(r) for r in rangees]
        h = float(np.median([l.hauteur for r in rangees for l in r]))
        self.retrait = retraits(rangees, h)
        droites = np.array([r[-1].droite for r in rangees])
        longueurs = droites - np.array([r[0].gauche for r in rangees])
        pleines = longueurs > 0.85 * longueurs.max()
        self.reste = (np.median(droites[pleines]) - droites) / h
        self.largeur = float(longueurs.max()) / h
        ecarts = np.diff([r[0].y_gauche for r in rangees])
        interligne = float(np.median(ecarts)) if len(ecarts) >= 5 else 1.5 * h
        self.apres = np.append(ecarts / interligne, 99.0)
        hauteurs = np.array([np.median([l.hauteur for l in r]) for r in rangees])
        self.taille = hauteurs / np.median(hauteurs)
        traits = np.array([np.mean([l.trait for l in r]) for r in rangees])
        self.gras = traits / (np.median(traits) or 1)

    def centree(self, i):
        return (
            self.retrait[i] > 1.5 and len(self.textes[i]) <= 80
            and abs(self.retrait[i] - self.reste[i]) < 0.2 * self.largeur
        )

    def mot_cle(self, i):
        courte = self.retrait[i] + self.reste[i] > 0.4 * self.largeur
        return courte and bool(TITRE.match(self.textes[i]))

    def titre(self, i, en_haut):
        if not (self.centree(i) or self.mot_cle(i)):
            return False
        suivante = i + 1 < len(self.textes) and self.centree(i + 1)
        isolee = en_haut or self.apres[i - 1] > 1.5
        return isolee and (self.apres[i] > 1.4 or suivante)


FIN_DE_PHRASE = re.compile(r"[.!?…»”):*]$")


def petits_titres(m):
    """Rangées qui forment un petit titre au milieu du texte : {rangée: première rangée du titre}.

    Un petit titre est court, sans point final, entre une phrase finie et une phrase qui commence.
    Il faut en plus un signe visible : gras, grands caractères, majuscules, centrage ou espace.
    """
    n, trouves = len(m.textes), {}

    def possible(i):
        t = m.textes[i]
        lettres = [c for c in t if c.isalpha()]
        return (
            len(lettres) >= 3 and len(t) <= 90 and not re.search(r"[.,;:\-–—]$", t)
            and not re.match(r"[-–—*•]", t)
        )

    def marquee(i):
        lettres = [c for c in m.textes[i] if c.isalpha()]
        return m.gras[i] > 1.2 or m.taille[i] > 1.25 or (len(lettres) > 3 and all(c.isupper() for c in lettres))

    def debut_de_phrase(i):
        return bool(re.match(r"[^\w]*(\d|[^\W\d_])", m.textes[i])) and not re.match(r"[^\w]*[a-zà-öø-ÿœ]", m.textes[i])

    i = 0
    while i < n - 1:
        fin = i  # un titre long tient sur deux ou trois rangées semblables
        while marquee(i) and fin + 1 < n - 1 and fin < i + 2 and marquee(fin + 1) and m.apres[fin] < 1.5:
            fin += 1
        suite = fin + 1
        corps = not marquee(suite) and (m.reste[suite] < 0.15 * m.largeur or FIN_DE_PHRASE.search(m.textes[suite]))
        court = m.retrait[i] + m.reste[i] > 0.12 * m.largeur
        a_droite = m.retrait[i] > 0.3 * m.largeur and not m.centree(i)  # une signature, une date
        ecart = m.apres[i - 1] > 1.3 if i else m.apres[fin] > 1.25
        visible = marquee(i) or (court and (ecart or m.centree(i)))
        if (
            visible and corps and not a_droite
            and all(possible(k) for k in range(i, fin + 1)) and debut_de_phrase(i) and debut_de_phrase(suite)
            and (i == 0 or i - 1 in trouves or FIN_DE_PHRASE.search(m.textes[i - 1]))
        ):
            trouves.update({k: i for k in range(i, fin + 1)})
        i = fin + 1
    return trouves


def gene(rangees):
    """Raisons de croire qu'une partie du texte est cachée ou illisible (main, reflet, flou...)."""
    if len(rangees) < 8:
        return []
    m, n, raisons = Mesures(rangees), len(rangees), []
    h = float(np.median([l.hauteur for r in rangees for l in r]))
    corps = [i for i in range(n) if not m.centree(i)]
    # Dans un texte justifié, une ligne ne s'arrête tôt qu'en fin de paragraphe : si la suivante
    # reprend à la marge, c'est que la fin est cachée.
    droite = [
        i for i in corps[:-1]
        if m.reste[i] > 2.8 and m.retrait[i + 1] < 0.4 and m.apres[i] < 1.4
    ]
    autres = [i for i in corps if i not in droite]
    justifie = sum(abs(m.reste[i]) < 2 for i in autres) > 0.6 * len(autres)
    # Une main a un contour régulier ; des vers ou un texte non justifié varient au hasard.
    voisines = [i for i in droite if any(
        j in droite and abs(m.reste[i] - m.reste[j]) < 1.3 for j in (i - 1, i + 1)
    )]
    serie = any(i + 1 in voisines and i + 2 in voisines for i in voisines)
    if justifie and serie and len(voisines) > 0.7 * len(droite):
        raisons.append("la fin de plusieurs lignes semble cachée")
    # Plusieurs débuts de ligne décalés, chacun différemment : ce n'est pas une citation en retrait.
    suite = []
    for i in [*corps, n + 1]:
        if suite and (i != suite[-1] + 1 or i >= n or m.retrait[i] < 1.5):
            if len(suite) >= 3 and np.ptp(m.retrait[suite]) > 1:
                raisons.append("le début de plusieurs lignes semble caché")
                break
            suite = []
        if i < n and m.retrait[i] >= 1.5:
            suite.append(i)
    trouees = sum(
        any(b.gauche - a.droite > 3 * h for a, b in zip(r, r[1:])) for r in rangees
    )
    if trouees >= 2:
        raisons.append("le milieu de plusieurs lignes semble caché")
    if any(m.apres[i] > 5 for i in corps[1:-1] if i + 1 in corps):
        raisons.append("des lignes n'ont pas pu être lues au milieu de la page")
    if sum(min(l.confiance for l in r) < 0.8 for r in rangees) >= 3:
        raisons.append("plusieurs lignes sont mal lues")
    return raisons


def passages_incertains(rangees, texte, langue):
    trouves = []
    for r in rangees:
        for l in r:
            if l.confiance < 0.85:
                bout = re.sub(r"\s*[^\W_]*[-‐]$", "", typographie(l.texte.lstrip("(*) "), langue)).strip()
                if len(bout) > 3 and bout in texte:
                    trouves.append(bout)
    return trouves


def composer(rangees, langue):
    """Rangées -> (texte balisé, suite, lignes sans doute sautées)."""
    m = Mesures(rangees)
    blocs, trous = [], []
    en_haut, apres_titre, suite = True, False, False
    petits = petits_titres(m)
    for i, texte in enumerate(m.textes):
        if re.fullmatch(r"[*•⁂·\s]+", texte):
            blocs.append("* * *")
            en_haut, apres_titre = False, True
            continue
        if m.titre(i, en_haut or (apres_titre and blocs[-1].startswith("#"))):
            if m.mot_cle(i) or not blocs:
                blocs.append("# " + texte)
            elif en_haut and blocs[-1].startswith("# ") and TITRE.match(blocs[-1][2:]):
                blocs.append("## " + texte)
            elif en_haut or (apres_titre and blocs[-1].startswith("#")):
                blocs[-1] += " " + texte  # titre sur plusieurs lignes
            else:
                blocs.append("### " + texte)
            apres_titre = True
            continue
        if i in petits and not m.mot_cle(i):
            if petits[i] < i and blocs[-1].startswith("### "):
                blocs[-1] = joindre(blocs[-1], texte, langue)
            else:
                blocs.append("### " + texte)
            en_haut, apres_titre = False, True
            continue
        if i == 0:
            suite = m.retrait[i] <= 0.4
        if not blocs or apres_titre or m.retrait[i] > 0.4:
            blocs.append(texte)
        else:
            if m.apres[i - 1] > 1.6 and m.reste[i - 1] < 1:
                trous.append(m.textes[i - 1])
            blocs[-1] = joindre(blocs[-1], texte, langue)
        en_haut = apres_titre = False
    return typographie("\n\n".join(blocs), langue), suite, trous


DEBUT_NOTE = re.compile(r"\(?(\*{1,3})\)?\s*(?=[^\s*])")
APPEL = re.compile(r"(?<=[\w»”!?.,…])(?:(?<!\d)[ \u00a0])?(?:\((\*{1,3})\)|(\*{1,3}))(?=[\s.,;:!?)»”]|$)")


def separer_notes(rangees, langue):
    """Sépare le texte des notes à astérisque du bas de la page : (rangées, [(astérisques, note)]).

    Des astérisques vides signalent une note reconnue à sa place et à ses petits caractères,
    mais dont l'astérisque n'a pas été lu.
    """
    if len(rangees) < 2:
        return rangees, []
    m = Mesures(rangees)
    appels = [(i, a or b) for i, t in enumerate(m.textes) for a, b in APPEL.findall(t)]
    hauteurs = np.array([np.median([l.hauteur for l in r]) for r in rangees])

    def petite(i):
        return np.median(hauteurs[i:]) < 0.92 * np.median(hauteurs[:i])

    marquees = [i for i in range(1, len(rangees)) if DEBUT_NOTE.match(m.textes[i])]
    def appelee(i):
        signe = DEBUT_NOTE.match(m.textes[i])[1]
        return i > len(rangees) / 2 and any(j < i and s == signe for j, s in appels)

    fin = len(rangees)
    debut = next((i for i in marquees if m.apres[i - 1] > 1.4 or petite(i) or appelee(i)), fin)
    if len(appels) > sum(i >= debut for i in marquees):
        debut = next((
            i for i in range(1, debut) if m.apres[i - 1] > 1.6 and (petite(i) or debut < fin)
        ), debut)
    notes = []
    for i in range(debut, len(rangees)):
        marque = DEBUT_NOTE.match(m.textes[i])
        if marque or not notes:
            notes.append((marque[1] if marque else "", m.textes[i][marque.end() if marque else 0:]))
        else:
            notes[-1] = notes[-1][0], joindre(notes[-1][1], m.textes[i], langue)
    if not appels and not any(signe for signe, _ in notes):
        return rangees, []
    return rangees[:debut], [(signe, typographie(note, langue)) for signe, note in notes]


def placer_notes(texte, notes):
    """Met chaque note entre parenthèses après son appel : (texte, notes restées sans appel)."""
    restantes = list(notes)

    def placer(appel):
        signe = appel[1] or appel[2]
        note = next((n for n in restantes if n[0] == signe), None) or next(
            (n for n in restantes if not n[0]), None)
        if note is None:
            return appel[0]
        restantes.remove(note)
        contenu = re.sub(r"(?<!\betc)(?<![.\s]\w)(?<!\.)\.$", "", note[1].strip())
        return f"{signe} ({contenu})"

    texte = APPEL.sub(placer, texte)
    # Rien ne se perd : une note dont l'appel n'a pas été lu reste en bas de la page.
    return "\n\n".join([texte, *(f"{signe} {note}".strip() for signe, note in restantes)]), restantes


def cle(texte):
    return " ".join(re.findall(r"[^\W\d_]+", texte.lower()))


def ressemble(a, b):
    if not a or not b or 2 * min(len(a), len(b)) < 0.85 * (len(a) + len(b)):
        return False
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() > 0.85


def numero_isole(texte):
    """Numéro de page seul sur sa rangée, même avec un « o » lu pour un zéro ; sinon une chaîne vide."""
    nu = re.sub(r"^\W+|\W+$", "", texte)
    if re.fullmatch(r"[\doOlI]{2,4}", nu) and re.search(r"\d", nu):
        nu = nu.translate(str.maketrans("oOlI", "0011"))
    return nu if re.fullmatch(r"\d{1,4}", nu) else ""


def haut_de_page(m, sommets, numero_en_haut):
    """La première rangée rappelle-t-elle le livre ou le chapitre en cours ?

    Rend 2 si elle revient sur d'autres pages, 1 si seule sa forme la trahit, sinon 0.
    `sommets` décrit les premières rangées de toutes les pages : [(clé, écart, taille)].
    """
    if len(m.textes) < 2:
        return 0
    haut, suivante = m.textes[0], m.textes[1]
    avec_numero = re.search(r"^\d{2,4}\s+\D|\D\s+\d{2,4}$", haut)
    court = m.retrait[0] + m.reste[0] > 0.12 * m.largeur or (
        # Titre d'un côté, numéro de l'autre : la rangée est large, mais presque vide.
        avec_numero and len(haut) < 0.75 * np.median([len(t) for t in m.textes])
    )
    if not cle(haut) or not court or re.match(r"[-–—•*]", haut) or re.search(r"[.,;:!-]$", haut):
        return 0

    # Une autre photo de la même page ne prouve rien : le texte qui suit doit être différent.
    suite = [cle(t) for t in m.textes[2:4]]
    ailleurs = [
        d[k][1] for d in sommets for k in range(min(3, len(d) - 1))
        if ressemble(cle(haut), d[k][0]) and not any(ressemble(t, x[0]) for t in suite for x in d[k + 2:k + 4])
    ]
    # Au début du chapitre, le même titre est plus grand ou plus détaché du texte : on le garde.
    ouverture = m.apres[0] > 1.4 * np.median(ailleurs or [99]) or m.taille[0] > 1.3
    if ailleurs and not ouverture:
        return 2
    if m.mot_cle(0) or m.centree(1) or m.apres[0] > 4:
        return 0
    if avec_numero or re.match(r"[^\w]*[a-zà-öø-ÿœ]", suivante):
        return int(m.apres[0] > 1.15)
    if m.gras[0] > 1.12 or m.taille[0] > 1.3:
        return 0  # un petit titre qui se trouve en haut de la page
    return int(m.apres[0] > 1.15 or numero_en_haut or m.centree(0))


def finaliser(colonnes_par_image, langue):
    """{image: [Colonne]} -> ({image: [PageLue]}, titres courants retirés)."""
    sommets = []
    for c in (c for colonnes in colonnes_par_image.values() for c in colonnes):
        m = Mesures(c.rangees)
        # Le numéro peut occuper seul la première rangée : il ne compte pas.
        sommets.append([
            x for x in zip(map(cle, m.textes), m.apres, m.taille) if x[0]
        ][:6])
    resultats, courants = {}, []
    for image, colonnes in colonnes_par_image.items():
        pages = []
        for c in colonnes:
            rangees, numero, remarques = list(c.rangees), "", []
            numero_en_haut = False
            m = Mesures(rangees)
            if len(rangees) > 1 and numero_isole(m.textes[-1]):
                numero = numero_isole(m.textes[-1])
                rangees.pop()
            elif len(rangees) > 1 and re.fullmatch(r"\d{1,4}", m.textes[0]) and m.apres[0] < 3:
                numero = m.textes[0]
                rangees.pop(0)
                numero_en_haut = True

            for tour in range(2):  # le titre du livre et celui du chapitre sont parfois l'un sous l'autre
                m = Mesures(rangees)
                rappel = haut_de_page(m, sommets, numero_en_haut)
                if not rappel or (tour and rappel < 2):
                    break
                haut = m.textes[0]
                rangees.pop(0)
                courants.append(re.sub(r"^\d+\s*|\s*\d+$", "", haut))
                numero = numero or "".join(re.findall(r"^\d+|\d+$", haut)[:1])
                if rappel == 1:
                    remarques.append(f"ligne de haut de page retirée : « {haut} »")
                if not numero and len(rangees) > 1 and re.fullmatch(r"\d{1,4}", texte_rangee(rangees[0])):
                    numero = texte_rangee(rangees.pop(0))

            toutes = rangees
            rangees, notes = separer_notes(rangees, langue)
            texte, suite, trous = composer(rangees, langue)
            texte, seules = placer_notes(texte, notes)
            remarques += [f"note de bas de page sans appel trouvé : « {n[:45]} »" for _, n in seules]
            if c.coupee:
                remarques.append("texte coupé par le bord de l'image")
            if c.incomplete:
                remarques.append("lecture peut-être incomplète, à comparer avec l'image")
            remarques += [f"ligne peut-être sautée après « …{t[-45:]} »" for t in trous]
            suspects = mots_suspects(texte, langue)
            if suspects:
                remarques.append("mots à relire : " + ", ".join(suspects))
            raisons = gene(rangees)
            if c.coupee:
                raisons.insert(0, "le texte est coupé par le bord de l'image")
            if c.incomplete and not raisons:
                raisons.append("une partie du texte n'a pas pu être lue")
            nombre = len(re.findall(r"\w{4,}", texte))
            if len(suspects) >= 8 and len(suspects) > 0.12 * nombre:
                raisons.append("beaucoup de mots sont inconnus (la langue du livre est-elle la bonne ?)")
            pages.append(PageLue(
                numero, texte, suite, remarques, suspects,
                passages_incertains(toutes, texte, langue), raisons,
            ))
        resultats[image] = pages
    return resultats, courants
