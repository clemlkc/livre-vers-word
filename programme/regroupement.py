"""Réunit les pages lues dans une ou plusieurs vidéos : doublons fusionnés, ordre croissant."""

import re
from bisect import bisect_right
from difflib import SequenceMatcher
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import lecture_locale


@dataclass
class Page:
    """Une page telle que lue sur une image."""
    id: str
    video: int  # rang de la vidéo dans le livre
    rang: float  # position dans la vidéo
    texte: str
    numero: int | None = None
    suite: bool = False
    remarques: list = field(default_factory=list)
    coupee: bool = False
    incomplete: bool = False
    nettete: float = 0.0
    corrigee: bool = False  # relue par l'utilisateur
    numero_corrige: bool = False
    suspects: list = field(default_factory=list)
    corrections: list = field(default_factory=list)  # [mot lu, mot corrigé] par le logiciel
    passages: list = field(default_factory=list)
    reprendre: list = field(default_factory=list)  # raisons de photographier la page à nouveau
    reprise_de: str = ""  # page que celle-ci remplace, à la demande de l'utilisateur


@dataclass
class Groupe:
    """Une page du livre, avec toutes ses versions ; la première est retenue."""
    versions: list
    numero: int | None = None
    deduit: bool = False  # numéro non lu, calculé d'après les pages voisines
    remarques: list = field(default_factory=list)

    @property
    def page(self):
        return self.versions[0]


def mots(texte):
    return re.findall(r"\w+", texte.lower())


def empreinte(texte):
    """Suites de 3 mots : deux lectures de la même page en partagent la plupart."""
    m = mots(texte)
    return {tuple(m[i:i + 3]) for i in range(len(m) - 2)}


def ressemblance(a, b):
    """Part commune, rapportée au texte le plus court : une page coupée ressemble à l'entière."""
    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


def ecarter_numeros_incoherents(pages, empreintes):
    """Dans une vidéo les numéros montent. Un numéro isolé qui rompt la suite est mal lu."""
    par_video = defaultdict(list)
    for p in pages:
        if p.numero is not None:
            par_video[p.video].append(p)
    for lues in par_video.values():
        lues.sort(key=lambda p: p.rang)
        # Plus longue suite croissante.
        fins, indices, precedent = [], [], {}
        for i, p in enumerate(lues):
            k = bisect_right(fins, p.numero)
            fins[k:k + 1] = [p.numero]
            indices[k:k + 1] = [i]
            precedent[i] = indices[k - 1] if k else None
        suite, i = set(), indices[-1]
        while i is not None:
            suite.add(i)
            i = precedent[i]
        if len(suite) < 0.6 * len(lues):
            continue  # vidéo filmée dans le désordre : on ne peut rien conclure
        for i, p in enumerate(lues):
            if i in suite or p.numero_corrige:
                continue
            # Retour en arrière : le numéro suit celui d'à côté, ou la même page est lue ailleurs.
            avant = lues[i - 1].numero if i else None
            apres = lues[i + 1].numero if i + 1 < len(lues) else None
            confirme = p.numero in (
                avant and avant + 1, apres and apres - 1
            ) or any(
                q is not p and q.numero == p.numero
                and ressemblance(empreintes[p.id], empreintes[q.id]) > 0.3
                for q in pages
            )
            if not confirme:
                p.remarques.append(f"numéro lu « {p.numero} » incohérent avec les pages voisines, ignoré")
                p.numero = None


def regrouper(pages, preferees=(), separees=()):
    """Pages lues -> pages du livre. `separees` : pages que l'utilisateur a dites différentes."""
    pages = [p for p in pages if p.texte.strip()]
    empreintes = {p.id: empreinte(p.texte) for p in pages}
    ecarter_numeros_incoherents(pages, empreintes)
    chef = {p.id: p.id for p in pages}

    def racine(i):
        while chef[i] != i:
            i = chef[i]
        return i

    def fusionner(a, b):
        chef[racine(b.id)] = racine(a.id)

    libres = [p for p in pages if p.id not in separees]

    # 1. Même numéro de page.
    par_numero = defaultdict(list)
    for p in libres:
        if p.numero is not None:
            par_numero[p.numero].append(p)
    for numero, memes in par_numero.items():
        for i, p in enumerate(memes):
            for q in memes[:i]:
                ea, eb = empreintes[p.id], empreintes[q.id]
                # Garde-fou : deux longs textes sans rien de commun ne sont pas la même page.
                if min(len(ea), len(eb)) > 30 and ressemblance(ea, eb) < 0.1:
                    p.remarques.append(f"une autre page porte aussi le numéro {numero}, avec un texte différent")
                else:
                    fusionner(q, p)

    # 2. Même texte, quand le numéro manque ou a été mal lu.
    index, par_id = defaultdict(list), {p.id: p for p in libres}
    for p in libres:
        communs = Counter(i for suite in empreintes[p.id] for i in index[suite])
        for autre, _ in communs.items():
            q = par_id[autre]
            if racine(p.id) == racine(autre) or min(len(empreintes[p.id]), len(empreintes[autre])) < 5:
                continue
            numeros_differents = None not in (p.numero, q.numero) and p.numero != q.numero
            if ressemblance(empreintes[p.id], empreintes[autre]) > (0.8 if numeros_differents else 0.6):
                fusionner(q, p)
        for suite in empreintes[p.id]:
            index[suite].append(p.id)

    # 3. Page reprise par l'utilisateur, même si l'ancienne était illisible.
    for p in libres:
        q = par_id.get(p.reprise_de)
        if q and racine(p.id) != racine(q.id):
            if None in (p.numero, q.numero) or p.numero == q.numero:
                fusionner(q, p)
            else:
                p.remarques.append(f"reprise de la page {q.numero}, mais le numéro lu est {p.numero}")

    ensembles = defaultdict(list)
    for p in pages:
        ensembles[racine(p.id)].append(p)
    groupes = [composer_groupe(v, set(preferees)) for v in ensembles.values()]
    return numeroter(ordonner(groupes))


def composer_groupe(versions, preferees):
    longueur = max(len(mots(p.texte)) for p in versions)

    def qualite(p):
        return (
            p.id in preferees, bool(p.reprise_de), p.corrigee,
            not p.coupee, not p.reprendre, not p.incomplete,
            round(len(mots(p.texte)) / longueur, 1), -len(p.suspects) - len(p.corrections), p.nettete,
        )

    versions = sorted(versions, key=qualite, reverse=True)
    corriges = [p.numero for p in versions if p.numero_corrige]
    lus = [p.numero for p in versions if p.numero is not None]
    numero = corriges[0] if corriges else Counter(lus).most_common(1)[0][0] if lus else None
    return Groupe(versions, numero, remarques=list(versions[0].remarques))


def ordonner(groupes):
    """Ordre croissant ; une page sans numéro reste à côté de ses voisines dans la vidéo."""
    suite = defaultdict(list)
    for g in groupes:
        for p in g.versions:
            suite[p.video].append((p.rang, g))
    for lues in suite.values():
        lues.sort(key=lambda x: x[0])

    def cle(g):
        premiere = min((p.video, p.rang) for p in g.versions)
        if g.numero is not None:
            return (g.numero, 0, premiere)
        for sens in (-1, 1):
            for p in g.versions:
                lues = suite[p.video]
                i = next(k for k, (rang, _) in enumerate(lues) if rang == p.rang)
                k, distance = i + sens, 1
                while 0 <= k < len(lues):
                    if lues[k][1].numero is not None:
                        return (lues[k][1].numero, -sens * distance, premiere)
                    k, distance = k + sens, distance + 1
        return (float("inf"), 0, premiere)

    return sorted(groupes, key=cle)


def numeroter(groupes):
    """Déduit les numéros manquants quand les voisines ne laissent aucun doute."""
    connus = [i for i, g in enumerate(groupes) if g.numero is not None]
    if not connus:
        return groupes
    for a, b in zip(connus, connus[1:]):
        if b - a > 1 and groupes[b].numero - groupes[a].numero == b - a:
            for i in range(a + 1, b):
                groupes[i].numero, groupes[i].deduit = groupes[a].numero + i - a, True
    # Une seule page au bout : la suivante ou la précédente.
    for bout, voisin, pas in ((len(groupes) - 1, connus[-1], 1), (0, connus[0], -1)):
        if abs(bout - voisin) == 1 and groupes[voisin].numero + pas > 0:
            groupes[bout].numero, groupes[bout].deduit = groupes[voisin].numero + pas, True
    return groupes


def manquantes(groupes):
    """Numéros absents entre la première et la dernière page, en intervalles [début, fin]."""
    n = sorted({g.numero for g in groupes if g.numero is not None})
    return [[a + 1, b - 1] for a, b in zip(n, n[1:]) if b - a > 1]


def paragraphes(texte):
    return [" ".join(b.split("\n")) for b in re.split(r"\n\s*\n", texte.strip())]


def en_clair(texte):
    """Texte montré à l'utilisateur : un paragraphe par ligne, sans marque de titre."""
    return "\n".join(re.sub(r"^#{1,3} ", "", p) for p in paragraphes(texte))


def depuis_clair(clair, ancien):
    """Inverse de `en_clair` : les titres de l'ancien texte restent des titres, même corrigés."""
    lignes = [" ".join(l.split(" ")) for l in clair.split("\n") if l.strip()]
    anciens = paragraphes(ancien)
    marques = [re.match(r"(?:#{1,3} )?", p)[0] for p in anciens]
    nus = [p[len(m):] for p, m in zip(anciens, marques)]
    resultat = list(lignes)
    for op, i1, i2, j1, j2 in SequenceMatcher(None, nus, lignes, autojunk=False).get_opcodes():
        for i in range(i1, i2) if op in ("equal", "replace") else ():
            j = j1 + i - i1
            if op == "replace":
                proche = lambda j: SequenceMatcher(None, nus[i], lignes[j]).ratio()
                j = max(range(j1, j2), key=proche)
                if proche(j) <= 0.5:
                    continue
            if marques[i]:
                resultat[j] = marques[i] + lignes[j].strip()
    return "\n\n".join(l.strip() for l in resultat)


def assembler(choisies, toutes, langue):
    """Texte mis bout à bout. Une phrase ne continue que si les deux pages se suivent vraiment."""
    rang = {id(g): i for i, g in enumerate(toutes)}
    blocs, precedent = [], None
    for g in choisies:
        nouveaux = paragraphes(g.page.texte)
        se_suivent = precedent is not None and rang[id(g)] == rang[id(precedent)] + 1 and (
            None in (g.numero, precedent.numero) or g.numero == precedent.numero + 1
        )
        speciaux = ("#", "* * *", "[Page non")
        if (
            se_suivent and g.page.suite
            and not blocs[-1].startswith(speciaux) and not nouveaux[0].startswith(speciaux)
        ):
            blocs[-1] = lecture_locale.joindre(blocs[-1], nouveaux.pop(0), langue)
        blocs += nouveaux
        precedent = g
    return blocs


def deviner_titre(courants, blocs):
    """Le titre courant le plus fréquent qui n'est pas un titre de chapitre."""
    chapitres = [lecture_locale.cle(b) for b in blocs if b.startswith("#")]
    candidats = [
        c for c in courants
        if not any(lecture_locale.ressemble(lecture_locale.cle(c), t) for t in chapitres)
    ]
    return Counter(candidats).most_common(1)[0][0] if candidats else ""
