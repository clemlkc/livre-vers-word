"""Livres, vidéos et pages : ce qui est gardé sur le disque, et la file de transcription."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait
from itertools import islice
import json
import os
import queue
import re
import shutil
import threading
import time
import uuid
from dataclasses import asdict
from pathlib import Path

import conflits
import document_word
import documents
import extraction
import lecture_locale
import regroupement
from lecture_locale import Colonne, Ligne

VIDEOS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".mts", ".3gp"}
# Version du fichier bibliotheque.json. À augmenter, avec une étape dans `mettre_a_niveau`,
# chaque fois qu'un changement rendrait l'ancien fichier illisible ou incomplet.
FORMAT = 4
COEURS = os.cpu_count() or 2
# Deux vidéos à la fois si l'ordinateur le permet ; les autres attendent leur tour.
SIMULTANEES = 2 if COEURS >= 8 else 1


class Introuvable(Exception):
    pass


class Interrompu(Exception):
    pass


def identifiant():
    return uuid.uuid4().hex[:12]


def ecrire_json(chemin, donnees):
    """Écriture en deux temps : une coupure ne laisse jamais un fichier à moitié écrit."""
    provisoire = chemin.with_suffix(".tmp")
    provisoire.write_text(json.dumps(donnees, ensure_ascii=False, indent=1), "utf-8")
    for essai in range(5):
        try:
            provisoire.replace(chemin)
            return
        except PermissionError:  # sous Windows, un antivirus tient parfois le fichier
            time.sleep(0.1 * (essai + 1))
    provisoire.replace(chemin)


class Bibliotheque:
    def __init__(self, racine):
        self.racine = Path(racine)
        self.dossier_videos = self.racine / "videos"
        self.dossier_word = self.racine / "Documents Word"
        self.dossier_videos.mkdir(parents=True, exist_ok=True)
        self.dossier_word.mkdir(exist_ok=True)
        self.fichier = self.racine / "bibliotheque.json"
        self.verrou = threading.RLock()
        self.change = threading.Condition(self.verrou)
        self.revision = 0
        self.file = queue.Queue()
        self.arrets = {}
        self.lectures = {}  # vidéo -> fiches lues
        self.textes = {}  # texte tiré des lectures, par livre
        self.calculs = {}  # pages déjà regroupées, par livre

        donnees = {"livres": {}, "videos": {}, "corrections": {}}
        if self.fichier.exists():
            donnees = json.loads(self.fichier.read_text("utf-8"))
        ancien = donnees.get("format", 1) if self.fichier.exists() else FORMAT
        if ancien > FORMAT:
            raise extraction.Erreur(
                "Vos livres ont été enregistrés par une version plus récente du logiciel. "
                "Installez cette version pour les ouvrir."
            )
        if ancien < FORMAT:
            sauvegarde = self.racine / f"bibliotheque - sauvegarde format {ancien}.json"
            if not sauvegarde.exists():
                shutil.copy2(self.fichier, sauvegarde)
        self.livres, self.videos = donnees["livres"], donnees["videos"]
        # Attachées à la page et non au livre : elles suivent la vidéo si on la range ailleurs.
        self.corrections = donnees.get("corrections", {})
        self.tranchees = set(donnees.get("tranchees", []))  # versions écartées après comparaison
        self.acceptees = set(donnees.get("acceptees", []))  # pages gênées, gardées telles quelles
        self.verifiees = set(donnees.get("verifiees", []))  # pages déclarées justes par l'utilisateur
        self.supprimees = set(donnees.get("supprimees", []))  # pages retirées, récupérables
        for vid, v in self.videos.items():
            lecture = self.dossier_videos / vid / "lecture.json"
            self.lectures[vid] = json.loads(lecture.read_text("utf-8")) if lecture.exists() else []
        if ancien < FORMAT:
            self.mettre_a_niveau(ancien)
        lecture_locale.PROCESSEURS = max(1, COEURS // SIMULTANEES)
        # Les pages de tous les fichiers en cours passent par ces lecteurs : un seul fichier
        # occupe ainsi toute la puissance de l'ordinateur.
        self.lecteurs = ThreadPoolExecutor(SIMULTANEES)
        for _ in range(SIMULTANEES):
            threading.Thread(target=self.travailler, daemon=True).start()
        # Travail interrompu par une fermeture : on reprend.
        for vid, v in self.videos.items():
            if v["etat"] in ("attente", "encours"):
                self.mettre_en_file(vid)

    def mettre_a_niveau(self, ancien):
        """Complète les données d'une version antérieure ; rien n'est retiré."""
        if ancien < 2:
            for v in self.videos.values():
                v.setdefault("genre", "video")
                v.setdefault("avis", "")
            for lid, l in self.livres.items():
                l.setdefault("distinctes", [])
                l.setdefault("mots_justes", [])
                # Une page déjà corrigée ou choisie à la main n'est pas à comparer de nouveau.
                for g in self.groupes(lid)[0]:
                    if g.page.corrigee or g.page.id in l["preferees"]:
                        self.tranchees |= {p.id for p in g.versions[1:]}
                        self.acceptees.add(g.page.id)
            self.calculs.clear()
        self.signaler()

    # ---------------------------------------------------------------- état

    def signaler(self, sauver=True):
        with self.verrou:
            if sauver:
                ecrire_json(self.fichier, {
                    "format": FORMAT, "livres": self.livres, "videos": self.videos,
                    "corrections": self.corrections, "tranchees": sorted(self.tranchees),
                    "acceptees": sorted(self.acceptees), "verifiees": sorted(self.verifiees),
                    "supprimees": sorted(self.supprimees),
                })
            self.revision += 1
            self.change.notify_all()

    def livre(self, lid):
        if lid not in self.livres:
            raise Introuvable("Ce livre n'existe plus.")
        return self.livres[lid]

    def video(self, vid):
        if vid not in self.videos:
            raise Introuvable("Ce fichier n'existe plus.")
        return self.videos[vid]

    def videos_de(self, lid):
        return [vid for vid, v in self.videos.items() if v["livre"] == lid]

    def etat(self):
        with self.verrou:
            return {
                "revision": self.revision,
                "simultanees": SIMULTANEES,
                "livres": [
                    {"id": lid, "titre": l["titre"], "langue": l["langue"],
                     "version": self.empreinte_livre(lid), "videos": len(self.videos_de(lid)),
                     "titre_trouve": self.groupes(lid)[1], "pages": len(self.groupes(lid)[0])}
                    for lid, l in self.livres.items()
                ],
                "videos": [
                    {"id": vid, "images": len(self.lectures[vid]), **v} for vid, v in self.videos.items()
                ],
            }

    def occupee(self):
        with self.verrou:
            return any(v["etat"] in ("attente", "encours") for v in self.videos.values())

    # -------------------------------------------------------------- livres

    def creer_livre(self, titre="", videos=()):
        with self.verrou:
            lid = identifiant()
            self.livres[lid] = {
                "titre": titre.strip(), "langue": "fr", "exclues": [],
                "preferees": [], "separees": [], "distinctes": [], "mots_justes": [], "modif": 0,
            }
            for vid in videos:
                self.video(vid)["livre"] = lid
            self.signaler()
            return lid

    def modifier_livre(self, lid, champs):
        with self.verrou:
            l = self.livre(lid)
            for nom in ("titre", "langue"):
                if nom in champs:
                    l[nom] = str(champs[nom]).strip()[:200]
            l["modif"] += 1
            self.signaler()

    def supprimer_livre(self, lid):
        """Les vidéos et leur texte ne sont pas perdus : ils repassent à classer."""
        with self.verrou:
            self.livre(lid)
            for vid in self.videos_de(lid):
                self.videos[vid]["livre"] = None
            del self.livres[lid]
            self.calculs.pop(lid, None)
            self.textes.pop(lid, None)
            self.signaler()

    # -------------------------------------------------------------- vidéos

    def ajouter(self, nom, livre, flux, taille, lot=None, remplace=None):
        """Ajoute une vidéo, un PDF ou une photo ; `lot` réunit les photos déposées ensemble."""
        nom = re.split(r"[\\/]", nom)[-1][:200] or "fichier"
        suffixe = Path(nom).suffix.lower()
        genre = (
            "video" if suffixe in VIDEOS else "pdf" if suffixe == ".pdf"
            else "photos" if suffixe in documents.PHOTOS else None
        )
        if genre is None:
            raise extraction.Erreur(f"« {nom} » n'est ni une vidéo, ni une photo, ni un PDF.")
        if shutil.disk_usage(self.racine).free < taille + 200_000_000:
            raise extraction.Erreur("Il n'y a plus assez de place sur le disque.")
        with self.verrou:
            v = self.videos.get(lot)
            if genre == "photos" and v and v["genre"] == "photos" and v["etat"] == "prete":
                vid, rang = lot, len(v["photos"]) + 1
            else:
                vid, rang, lot = identifiant(), 1, None
        dossier = self.dossier_videos / vid
        dossier.mkdir(exist_ok=True)
        fichier = f"photo_{rang:04d}{suffixe}" if genre == "photos" else f"{genre}{suffixe}"
        try:
            with open(dossier / fichier, "wb") as f:
                reste = taille
                while reste:
                    morceau = flux.read(min(1 << 20, reste))
                    if not morceau:
                        raise extraction.Erreur("L'ajout du fichier a été interrompu.")
                    f.write(morceau)
                    reste -= len(morceau)
        except BaseException:
            if lot:
                (dossier / fichier).unlink(missing_ok=True)
            else:
                shutil.rmtree(dossier, ignore_errors=True)
            raise
        with self.verrou:
            if lot:
                if vid not in self.videos:
                    raise Introuvable("Ces photos ont été retirées pendant l'ajout.")
                v = self.videos[vid]
                v["photos"].append([fichier, nom])
                v["taille"] += taille
                v["nom"] = f"{len(v['photos'])} photos, de {v['photos'][0][1]} à {nom}"
            else:
                self.lectures[vid] = []
                v = self.videos[vid] = {
                    "genre": genre, "nom": nom, "fichier": fichier, "taille": taille,
                    "livre": livre if livre in self.livres else None, "avis": "",
                    "etat": "prete", "etape": "", "fraction": 0, "lues": 0, "total": 0, "erreur": "",
                }
                if genre == "photos":
                    v["photos"] = [[fichier, nom]]
                if remplace and v["livre"]:
                    self.preparer_reprise(v, remplace)
            self.signaler()
        return vid

    def preparer_reprise(self, v, pid):
        l = self.livres[v["livre"]]
        v["remplace"] = pid
        for g in self.groupes(v["livre"])[0]:
            ids = {p.id for p in g.versions}
            if pid in ids:
                v["nom"] = f"Reprise de la page {g.numero or 'sans numéro'} : {v['nom']}"
                l["preferees"] = [i for i in l["preferees"] if i not in ids]
        l["modif"] += 1

    def ranger_video(self, vid, lid):
        with self.verrou:
            if lid is not None:
                self.livre(lid)
            self.video(vid)["livre"] = lid
            self.signaler()

    def supprimer_video(self, vid):
        self.arreter(vid)
        with self.verrou:
            self.video(vid)
            del self.videos[vid]
            self.lectures.pop(vid, None)
            self.oublier_corrections(vid)
            self.signaler()
        # Une lecture en cours peut encore tenir le fichier : on réessaie un peu.
        def effacer():
            for _ in range(20):
                shutil.rmtree(self.dossier_videos / vid, ignore_errors=True)
                if not (self.dossier_videos / vid).exists():
                    return
                time.sleep(1)
        threading.Thread(target=effacer, daemon=True).start()

    def oublier_corrections(self, vid, sauf=" "):
        for pid in [p for p in self.corrections if p.startswith(vid + "/") and sauf not in p]:
            del self.corrections[pid]
        for ensemble in (self.tranchees, self.acceptees, self.verifiees, self.supprimees):
            ensemble -= {p for p in ensemble if p.startswith(vid + "/") and sauf not in p}

    # ------------------------------------------------------ file d'attente

    def lancer(self, vids):
        with self.verrou:
            for vid in vids:
                if self.video(vid)["etat"] not in ("attente", "encours"):
                    self.mettre_en_file(vid)
            self.signaler()

    def mettre_en_file(self, vid):
        arret = threading.Event()
        self.arrets[vid] = arret
        self.videos[vid].update(etat="attente", etape="", fraction=0, lues=0, total=0, erreur="")
        self.file.put((vid, arret))

    def arreter(self, vid):
        with self.verrou:
            v = self.video(vid)
            if vid in self.arrets:
                self.arrets[vid].set()
            if v["etat"] == "attente":
                v.update(etat="terminee" if self.lectures[vid] else "prete")
                self.signaler()

    def travailler(self):
        while True:
            vid, arret = self.file.get()
            if arret.is_set() or vid not in self.videos:
                continue
            try:
                self.transcrire(vid, arret)
                fin = {"etat": "terminee", "etape": "", "fraction": 1}
            except Interrompu:
                # Le texte d'une transcription précédente est toujours là.
                fin = {"etat": "terminee" if self.lectures.get(vid) else "prete", "etape": "", "fraction": 0}
            except extraction.Erreur as e:
                fin = {"etat": "erreur", "erreur": str(e)}
            except Exception as e:  # une vidéo en échec ne doit pas bloquer les suivantes
                import traceback
                traceback.print_exc()
                fin = {"etat": "erreur", "erreur": f"Problème inattendu : {e}"}
            with self.verrou:
                if vid in self.videos and self.arrets.get(vid) is arret:
                    self.videos[vid].update(fin)
                    self.signaler()

    def lire_fiches(self, fiches, dossier, arret):
        """Lit plusieurs pages à la fois et les rend dans l'ordre."""
        def lire(fiche):
            if arret.is_set():
                raise Interrompu
            image = extraction.decoder((dossier / fiche["image"]).read_bytes())
            colonnes, tournee = documents.lire(image)
            if tournee is not None:
                (dossier / fiche["image"]).write_bytes(extraction.encoder(tournee))
            return fiche | {"dossier": dossier.name, "colonnes": [asdict(c) for c in colonnes]}

        restantes, en_cours = iter(fiches), deque()
        try:
            while True:
                # Peu de pages d'avance, pour que deux fichiers se partagent les lecteurs.
                for fiche in islice(restantes, SIMULTANEES + 1 - len(en_cours)):
                    en_cours.append(self.lecteurs.submit(lire, fiche))
                if not en_cours:
                    return
                yield en_cours.popleft().result()
        finally:
            # Rien ne doit plus toucher aux images quand le dossier sera effacé.
            for f in en_cours:
                f.cancel()
            wait([f for f in en_cours if not f.cancelled()])

    def transcrire(self, vid, arret):
        v = self.videos[vid]
        dossier = self.dossier_videos / vid
        dernier = [0.0]

        def suivi(etape, fraction, **champs):
            if arret.is_set():
                raise Interrompu
            maintenant = time.monotonic()
            if v["etape"] != etape or champs or maintenant - dernier[0] > 0.25:
                dernier[0] = maintenant
                with self.verrou:
                    v.update(etat="encours", etape=etape, fraction=round(fraction, 3), **champs)
                self.signaler(sauver=False)

        suivi("recherche" if v["genre"] == "video" else "images", 0)
        nouvelles = dossier / f"images_{identifiant()}"
        fiches = []
        try:
            illisibles = []
            if v["genre"] == "photos":
                photos = [(dossier / fichier, nom) for fichier, nom in v["photos"]]
                trouvees, illisibles = documents.extraire_photos(photos, nouvelles, suivi)
            elif v["genre"] == "pdf":
                trouvees = documents.extraire_pdf(dossier / v["fichier"], v["nom"], nouvelles, suivi)
            else:
                trouvees = extraction.extraire(dossier / v["fichier"], nouvelles, suivi)
            avis = f"Impossible d'ouvrir : {', '.join(illisibles)}" if illisibles else ""
            suivi("lecture", 0, lues=0, total=len(trouvees))
            for fiche in self.lire_fiches(trouvees, nouvelles, arret):
                fiches.append(fiche)
                suivi("lecture", len(fiches) / len(trouvees), lues=len(fiches), total=len(trouvees))
                with self.verrou:  # les pages apparaissent au fur et à mesure
                    if arret.is_set():
                        raise Interrompu
                    self.lectures[vid] = list(fiches)
            suivi("lecture", 1, lues=len(fiches), total=len(fiches))
        except BaseException:
            ancienne = dossier / "lecture.json"
            with self.verrou:
                if vid in self.videos:
                    self.lectures[vid] = json.loads(ancienne.read_text("utf-8")) if ancienne.exists() else []
            shutil.rmtree(nouvelles, ignore_errors=True)
            raise
        ecrire_json(dossier / "lecture.json", fiches)
        with self.verrou:
            v["avis"] = avis
            self.oublier_corrections(vid, sauf=nouvelles.name)
        for ancien in dossier.glob("images_*"):
            if ancien.name != nouvelles.name:
                shutil.rmtree(ancien, ignore_errors=True)

    # --------------------------------------------------------------- pages

    def empreinte_livre(self, lid):
        l = self.livres[lid]
        return "-".join([str(l["modif"])] + [
            f"{vid}.{len(self.lectures[vid])}.{self.lectures[vid][-1]['dossier'] if self.lectures[vid] else ''}"
            for vid in self.videos_de(lid)
        ])

    def lire_textes(self, lid, langue):
        colonnes, fiches = {}, {}
        for rang_video, vid in enumerate(self.videos_de(lid)):
            for rang, f in enumerate(self.lectures[vid]):
                cle = (rang_video, rang, vid)
                fiches[cle] = f
                colonnes[cle] = [
                    Colonne([[Ligne(**x) for x in r] for r in c["rangees"]], c["coupee"], c["incomplete"])
                    for c in f["colonnes"]
                ]
        lues, courants = lecture_locale.finaliser(colonnes, langue)
        return lues, courants, colonnes, fiches

    def groupes(self, lid):
        """Pages du livre, doublons fusionnés, et titre du livre lu en haut des pages."""
        return self.calculer(lid)[:2]

    def pages_supprimees(self, lid):
        return self.calculer(lid)[2]

    def calculer(self, lid):
        l, version = self.livre(lid), self.empreinte_livre(lid)
        if lid in self.calculs and self.calculs[lid][0] == version:
            return self.calculs[lid][1]
        lectures = (l["langue"], version.partition("-")[2])
        if self.textes.get(lid, (None,))[0] != lectures:
            self.textes[lid] = (lectures, self.lire_textes(lid, l["langue"]))
        lues, courants, colonnes, fiches = self.textes[lid][1]
        justes = {m.lower() for m in l["mots_justes"]}
        pages = []
        for (rang_video, rang, vid), contenu in lues.items():
            f = fiches[(rang_video, rang, vid)]
            for i, p in enumerate(contenu):
                pid = f"{vid}/{f['dossier']}/{f['image']}/{i}"
                c = self.corrections.get(pid, {})
                numero = c["numero"] if "numero" in c else int(p.numero) if p.numero else None
                texte = c.get("texte", p.texte)
                suspects = lecture_locale.mots_suspects(texte, l["langue"]) if "texte" in c else p.suspects
                a_la_main = "texte" in c and not c.get("fusion")
                passages, corrections = p.passages, []
                if not a_la_main:  # on ne touche pas au texte de l'utilisateur
                    texte, corrections = lecture_locale.corriger_simples(texte, l["langue"], justes)
                    if corrections:
                        corriges = {lu for lu, _ in corrections}
                        suspects = [m for m in suspects if m not in corriges]
                        passages = [lecture_locale.remplacer_mots(x, corrections) for x in passages]
                pages.append(regroupement.Page(
                    id=pid, video=rang_video, rang=rang + i / 10, numero=numero,
                    texte=texte, suite=p.suite,
                    remarques=[] if a_la_main else f["alertes"] + [
                        r for r in p.remarques if not r.startswith("mots à relire")
                    ],
                    suspects=suspects, corrections=corrections,
                    passages=[] if a_la_main else passages,
                    reprendre=[] if pid in self.acceptees else p.reprendre,
                    coupee=colonnes[(rang_video, rang, vid)][i].coupee,
                    incomplete=colonnes[(rang_video, rang, vid)][i].incomplete,
                    nettete=f["nettete"], corrigee="texte" in c, numero_corrige="numero" in c,
                ))
        retirees = regroupement.regrouper(
            [p for p in pages if p.id in self.supprimees], l["preferees"], set(l["separees"]),
        )
        pages = [p for p in pages if p.id not in self.supprimees]
        self.relier_reprises(lid, pages)
        groupes = regroupement.regrouper(pages, l["preferees"], set(l["separees"]))
        blocs = regroupement.assembler(groupes, groupes, l["langue"])
        resultat = groupes, regroupement.deviner_titre(courants, blocs), retirees
        self.calculs[lid] = (version, resultat)
        return resultat

    def relier_reprises(self, lid, pages):
        """Dans un fichier de reprise, choisit la page qui remplace celle à refaire."""
        textes = {p.id: p for p in pages}
        for vid in self.videos_de(lid):
            cible = self.videos[vid].get("remplace")
            candidates = [p for p in pages if p.id.startswith(vid + "/")]
            if not cible or not candidates:
                continue
            ancienne = textes.get(cible)
            if ancienne:
                e = regroupement.empreinte(ancienne.texte)
                candidates.sort(key=lambda p: (
                    p.numero is not None and p.numero == ancienne.numero,
                    regroupement.ressemblance(e, regroupement.empreinte(p.texte)),
                ), reverse=True)
            candidates[0].reprise_de = cible

    def sans_texte(self, lid):
        """Images où rien n'a pu être lu et que l'utilisateur n'a pas encore vues."""
        remplacees = {
            self.videos[vid].get("remplace") for vid in self.videos_de(lid)
            if any(f["colonnes"] for f in self.lectures[vid])
        }
        return [
            {"id": pid, "source": f.get("source") or f"{self.videos[vid]['nom']}, à {f['t']:.0f} s"}
            for vid in self.videos_de(lid) for f in self.lectures[vid]
            for pid in [f"{vid}/{f['dossier']}/{f['image']}/0"]
            if not f["colonnes"] and pid not in self.acceptees and pid not in remplacees
        ]

    def incluse(self, l, groupe):
        return not any(p.id in l["exclues"] for p in groupe.versions)

    def pages(self, lid):
        with self.verrou:
            l = self.livre(lid)
            groupes, titre_trouve = self.groupes(lid)
            incluses = [g for g in groupes if self.incluse(l, g)]
            justes = {m.lower() for m in l["mots_justes"]}
            memes_numeros = [
                [g.page.id for g in ensemble] for ensemble in
                conflits.memes_numeros(incluses, {*l["distinctes"], *l["separees"]})
            ]
            en_double = {i for ensemble in memes_numeros for i in ensemble}
            comparaisons = {g.page.id: conflits.morceaux_de(g, self.tranchees) for g in groupes}
            return {
                "id": lid, "titre": l["titre"], "langue": l["langue"],
                "version": self.empreinte_livre(lid),
                "titre_trouve": titre_trouve,
                # Une page supprimée exprès n'est pas une page oubliée.
                "manquantes": regroupement.manquantes(groupes + self.pages_supprimees(lid)),
                "supprimees": [
                    {"id": g.page.id, "numero": g.numero, "source": self.source(g.page.id)}
                    for g in self.pages_supprimees(lid)
                ],
                "sans_texte": self.sans_texte(lid),
                "memes_numeros": memes_numeros,
                "dictionnaire": self.decrire_dictionnaire(l, groupes),
                "pages": [
                    self.a_verifier(g, justes, comparaisons[g.page.id][1] or g.page.id in en_double) | {
                        "id": g.page.id, "numero": g.numero, "deduit": g.deduit,
                        "incluse": self.incluse(l, g), "texte": regroupement.en_clair(g.page.texte),
                        "corrigee": g.page.corrigee, "corrections": g.page.corrections,
                        "separee": g.page.id in l["separees"],
                        "conflit": self.decrire_conflit(*comparaisons[g.page.id]),
                        "chapitres": re.findall(r"^# (.+)$", g.page.texte, re.M),
                        "versions": [
                            {"id": p.id, "source": self.source(p.id), "coupee": p.coupee,
                             "tranchee": p.id in self.tranchees}
                            for p in g.versions
                        ],
                    }
                    for g in groupes
                ],
            }

    def a_verifier(self, g, justes, conflit):
        """Ce qui reste à vérifier sur une page ; rien si l'utilisateur l'a déclarée juste."""
        p, validee = g.page, g.page.id in self.verifiees
        points = {
            "suspects": [m for m in p.suspects if m.lower() not in justes],
            "passages": [x for x in p.passages if x.lower() not in justes],
            # Deux pages au même numéro sont déjà signalées parmi les conflits.
            "remarques": [r for r in g.remarques if not r.startswith("une autre page porte")],
            "reprendre": p.reprendre,
        }
        if len(points["suspects"]) < 8:
            points["reprendre"] = [r for r in p.reprendre if not r.startswith("beaucoup de mots")]
        if validee:
            points = dict.fromkeys(points, [])
        return points | {"validee": validee, "a_verifier": bool(conflit or any(points.values()))}

    def decrire_dictionnaire(self, l, groupes):
        """Mots déclarés justes dans ce livre, avec le nombre de pages où ils figurent."""
        return [
            {"mot": mot, "pages": sum(
                bool(re.search(rf"(?<!\w){re.escape(mot)}(?!\w)", g.page.texte, re.I)) for g in groupes
            )}
            for mot in sorted(l["mots_justes"], key=str.lower)
        ]

    def source(self, pid):
        vid, dossier, image, _ = pid.split("/")
        for f in self.lectures[vid]:
            if f["dossier"] == dossier and f["image"] == image and f.get("source"):
                return f["source"]
        return self.videos[vid]["nom"]

    def decrire_conflit(self, versions, morceaux):
        if not morceaux:
            return None
        return {
            "signature": conflits.signature(versions, morceaux), "morceaux": morceaux,
            "versions": [{"id": p.id, "source": self.source(p.id)} for p in versions],
        }

    def trouver_groupe(self, lid, pid):
        for g in self.groupes(lid)[0]:
            if any(p.id == pid for p in g.versions):
                return g
        raise Introuvable("Cette page n'existe plus.")

    def choisir_pages(self, lid, pids, incluses):
        with self.verrou:
            l = self.livre(lid)
            exclues = set(l["exclues"])
            par_id = {p.id: g for g in self.groupes(lid)[0] for p in g.versions}
            for pid in pids:
                if pid in par_id:
                    ids = {p.id for p in par_id[pid].versions}
                    exclues = exclues - ids if incluses else exclues | ids
            l["exclues"] = sorted(exclues)
            l["modif"] += 1
            self.signaler()

    def supprimer_page(self, lid, pid):
        """Retire la page et ses doublons du livre ; rien n'est effacé du disque."""
        with self.verrou:
            l = self.livre(lid)
            self.supprimees |= {p.id for p in self.trouver_groupe(lid, pid).versions}
            l["modif"] += 1
            self.signaler()

    def recuperer_page(self, lid, pid):
        with self.verrou:
            l = self.livre(lid)
            for g in self.pages_supprimees(lid):
                if any(p.id == pid for p in g.versions):
                    self.supprimees -= {p.id for p in g.versions}
            l["modif"] += 1
            self.signaler()

    def corriger_page(self, lid, pid, champs):
        with self.verrou:
            l = self.livre(lid)
            g = self.trouver_groupe(lid, pid)
            c = dict(self.corrections.get(pid, {}))
            texte = str(champs.get("texte", "")).replace("\r\n", "\n")
            if "texte" in champs and texte.strip() != regroupement.en_clair(g.page.texte):
                c["texte"] = regroupement.depuis_clair(texte, g.page.texte)
                c.pop("fusion", None)
                if not c["texte"]:
                    raise extraction.Erreur("Le texte est vide. Pour retirer la page, supprimez-la.")
            if "numero" in champs and champs["numero"] != g.numero:
                n = champs["numero"]
                if n is not None and not (isinstance(n, int) and 0 < n < 100000):
                    raise extraction.Erreur("Le numéro de page doit être un nombre positif.")
                c["numero"] = n
            self.corrections[pid] = c
            l["modif"] += 1
            self.signaler()

    def garder_version(self, lid, pid):
        with self.verrou:
            l = self.livre(lid)
            ids = {p.id for p in self.trouver_groupe(lid, pid).versions}
            l["preferees"] = [i for i in l["preferees"] if i not in ids] + [pid]
            self.tranchees = (self.tranchees | ids) - {pid}
            l["modif"] += 1
            self.signaler()

    def separer_page(self, lid, pid):
        """Deux pages fusionnées à tort : cette version redevient une page à part."""
        with self.verrou:
            l = self.livre(lid)
            self.trouver_groupe(lid, pid)
            l["separees"] = sorted({*l["separees"], pid})
            l["modif"] += 1
            self.signaler()

    def reunir_page(self, lid, pid):
        """Annule `separer_page`."""
        with self.verrou:
            l = self.livre(lid)
            l["separees"] = [p for p in l["separees"] if p != pid]
            l["modif"] += 1
            self.signaler()

    def trancher(self, lid, pid, signature, choix):
        """Enregistre le texte obtenu une fois tous les conflits d'une page tranchés."""
        with self.verrou:
            l = self.livre(lid)
            g = self.trouver_groupe(lid, pid)
            versions, morceaux = conflits.morceaux_de(g, self.tranchees)
            if not morceaux or conflits.signature(versions, morceaux) != signature:
                raise extraction.Erreur("Cette page vient de changer. Vérifiez à nouveau ses conflits.")
            variantes = [m for m in morceaux if isinstance(m, list)]
            if len(choix) != len(variantes) or not all(
                isinstance(c, int) and 0 <= c < len(v) for c, v in zip(choix, variantes)
            ):
                raise extraction.Erreur("Il reste des conflits à trancher sur cette page.")
            texte = conflits.appliquer(morceaux, choix)
            if texte != g.page.texte:
                self.corrections[g.page.id] = {
                    **self.corrections.get(g.page.id, {}), "texte": texte, "fusion": True,
                }
            self.tranchees |= {p.id for p in g.versions if p is not g.page}
            l["modif"] += 1
            self.signaler()

    def comparer_encore(self, lid, pid):
        """Annule les choix faits sur une page : ses versions sont de nouveau à départager."""
        with self.verrou:
            l = self.livre(lid)
            ids = {p.id for p in self.trouver_groupe(lid, pid).versions}
            self.tranchees -= ids
            for i in ids:
                if self.corrections.get(i, {}).get("fusion"):
                    del self.corrections[i]["texte"], self.corrections[i]["fusion"]
            l["modif"] += 1
            self.signaler()

    def marquer(self, lid, action, valeurs):
        """Réponses simples : pages distinctes, acceptées ou vérifiées, mots justes ou retirés."""
        with self.verrou:
            l = self.livre(lid)
            valeurs = [str(v)[:200] for v in valeurs]
            if action == "accepter":
                self.acceptees |= set(valeurs)
            elif action == "valider":
                self.verifiees |= set(valeurs)
            elif action == "devalider":
                self.verifiees -= set(valeurs)
            elif action == "retirer_mots":
                l["mots_justes"] = [m for m in l["mots_justes"] if m not in valeurs]
            else:
                nom = {"distinguer": "distinctes", "mots_justes": "mots_justes"}[action]
                l[nom] = sorted({*l[nom], *valeurs})
            l["modif"] += 1
            self.signaler()

    # ---------------------------------------------------------------- Word

    def creer_word(self, lid):
        with self.verrou:
            l = self.livre(lid)
            groupes, titre_trouve = self.groupes(lid)
            choisies = [g for g in groupes if self.incluse(l, g)]
            if not choisies:
                raise extraction.Erreur("Aucune page choisie. Cochez au moins une page.")
            blocs = regroupement.assembler(choisies, groupes, l["langue"])
            titre = l["titre"] or titre_trouve or "Livre sans titre"
            chemin = document_word.chemin_libre(self.dossier_word, titre)
            document_word.creer(chemin, blocs, l["langue"])
            return {"fichier": chemin.name, "pages": len(choisies),
                    "chapitres": sum(b.startswith("# ") for b in blocs)}
