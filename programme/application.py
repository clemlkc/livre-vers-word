"""Livre vers Word : le logiciel.

Un petit serveur local, accessible depuis cet ordinateur seulement, et une fenêtre qui l'affiche.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

RACINE = Path(os.environ.get("LIVRE_VERS_WORD") or Path.home() / "Livres transcrits")
INTERFACE = Path(__file__).with_name("interface")
PORT = int(os.environ.get("LIVRE_VERS_WORD_PORT") or 8765)
NOM = "livre-vers-word"
VERSION = 7  # à augmenter à chaque mise à jour livrée
TYPES = {
    ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8", ".jpg": "image/jpeg", ".ico": "image/x-icon",
}


class Serveur(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # sous Windows, cette option laisserait deux serveurs

    def __init__(self, port):
        super().__init__(("127.0.0.1", port), Requete)
        self.biblio = None
        self.fenetres = 0
        self.envois = 0
        self.maj = threading.Lock()
        self.derniere_activite = time.monotonic()

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


class Requete(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    # ------------------------------------------------------------- réponses

    def envoyer(self, code, corps, type_mime="application/json; charset=utf-8", cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", type_mime)
        self.send_header("Content-Length", str(len(corps)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(corps)

    def json(self, donnees, code=200):
        self.envoyer(code, json.dumps(donnees, ensure_ascii=False).encode())

    def refuser(self, code, message):
        self.close_connection = True  # le corps n'a peut-être pas été lu
        self.json({"erreur": message}, code)

    # ------------------------------------------------------------ aiguillage

    def traiter(self):
        import extraction
        from bibliotheque import Introuvable

        self.server.derniere_activite = time.monotonic()
        # Seule notre fenêtre peut parler au serveur : ni un autre site, ni un autre ordinateur.
        hote = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if hote not in ("127.0.0.1", "localhost"):
            return self.refuser(403, "Accès refusé.")
        if self.command != "GET" and self.headers.get("X-Livre") != "1":
            return self.refuser(403, "Accès refusé.")

        # Le corps est toujours lu, même inutile : resté dans la connexion, il gâcherait la requête
        # suivante. Seuls les fichiers ajoutés sont lus au fil de l'eau, par `ajouter`.
        if self.command != "PUT":
            taille = int(self.headers.get("Content-Length") or 0)
            if taille > 5_000_000:
                return self.refuser(413, "Texte trop long.")
            self.recu = self.rfile.read(taille)

        url = urlsplit(self.path)
        chemin = unquote(url.path)
        self.parametres = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            for methode, motif, action in ROUTES:
                m = re.fullmatch(motif, chemin)
                if m and methode == self.command:
                    return action(self, *m.groups())
            self.refuser(404, "Introuvable.")
        except Introuvable as e:
            self.refuser(404, str(e))
        except extraction.Erreur as e:
            self.refuser(400, str(e))
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.refuser(500, f"Problème inattendu : {e}")

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = traiter

    def corps(self):
        return json.loads(self.recu or b"{}")

    # --------------------------------------------------------------- actions

    def page_accueil(self):
        self.fichier_interface("index.html")

    def fichier_interface(self, nom):
        fichier = INTERFACE / nom
        if not fichier.is_file():
            return self.refuser(404, "Introuvable.")
        self.envoyer(200, fichier.read_bytes(), TYPES.get(fichier.suffix, "application/octet-stream"))

    def presence(self):
        self.json({"application": NOM, "version": VERSION})

    def evenements(self):
        """Envoie l'état complet à la fenêtre dès que quelque chose change."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.close_connection = True
        b, vue = self.server.biblio, -1
        self.server.fenetres += 1
        try:
            while True:
                with b.change:
                    if b.revision == vue:
                        b.change.wait(5)
                    nouveau = b.revision != vue
                    etat = b.etat() if nouveau else None
                    vue = b.revision
                texte = f"data: {json.dumps(etat, ensure_ascii=False)}\n\n" if nouveau else ": présent\n\n"
                self.wfile.write(texte.encode())
                self.wfile.flush()
                time.sleep(0.2)
        except OSError:
            pass
        finally:
            self.server.fenetres -= 1
            self.server.derniere_activite = time.monotonic()

    def lire_livre(self, lid):
        self.json(self.server.biblio.pages(lid))

    def creer_livre(self):
        c = self.corps()
        self.json({"id": self.server.biblio.creer_livre(c.get("titre", ""), c.get("videos", []))})

    def modifier_livre(self, lid):
        self.server.biblio.modifier_livre(lid, self.corps())
        self.json({})

    def supprimer_livre(self, lid):
        self.server.biblio.supprimer_livre(lid)
        self.json({})

    def ajouter(self):
        taille = int(self.headers.get("Content-Length") or 0)
        self.server.envois += 1
        try:
            p = self.parametres
            vid = self.server.biblio.ajouter(
                p.get("nom", ""), p.get("livre"), self.rfile, taille, p.get("lot"), p.get("remplace")
            )
        finally:
            self.server.envois -= 1
        self.json({"id": vid})

    def modifier_video(self, vid):
        self.server.biblio.ranger_video(vid, self.corps().get("livre"))
        self.json({})

    def supprimer_video(self, vid):
        self.server.biblio.supprimer_video(vid)
        self.json({})

    def lancer(self):
        self.server.biblio.lancer(self.corps()["videos"])
        self.json({})

    def arreter(self, vid):
        self.server.biblio.arreter(vid)
        self.json({})

    def modifier_pages(self, lid):
        c, b = self.corps(), self.server.biblio
        action = c.get("action")
        if action == "choisir":
            b.choisir_pages(lid, c["pages"], bool(c["incluses"]))
        elif action == "corriger":
            b.corriger_page(lid, c["page"], c)
        elif action == "garder":
            b.garder_version(lid, c["page"])
        elif action == "supprimer":
            b.supprimer_page(lid, c["page"])
        elif action == "recuperer":
            b.recuperer_page(lid, c["page"])
        elif action == "separer":
            b.separer_page(lid, c["page"])
        elif action == "trancher":
            b.trancher(lid, c["page"], c["signature"], c["choix"])
        elif action == "comparer":
            b.comparer_encore(lid, c["page"])
        elif action in ("accepter", "distinguer", "mots_justes", "retirer_mots", "valider", "devalider"):
            b.marquer(lid, action, c["valeurs"])
        elif action == "reunir":
            b.reunir_page(lid, c["page"])
        else:
            return self.refuser(400, "Action inconnue.")
        self.json({})

    def image(self, vid, dossier, nom):
        fichier = self.server.biblio.dossier_videos / vid / dossier / nom
        if not fichier.is_file():
            return self.refuser(404, "Introuvable.")
        donnees = fichier.read_bytes()
        if "mini" in self.parametres:
            import extraction
            donnees = extraction.encoder(extraction.reduire(extraction.decoder(donnees), 420), 80)
        self.envoyer(200, donnees, "image/jpeg", "private, max-age=86400")

    def creer_word(self, lid):
        self.json(self.server.biblio.creer_word(lid))

    def ouvrir(self):
        """Ouvre un document produit par le logiciel, ou le montre dans son dossier."""
        c, dossier = self.corps(), self.server.biblio.dossier_word
        fichier = dossier / Path(str(c.get("fichier", ""))).name
        if not fichier.is_file():
            return self.refuser(404, "Ce document n'est plus à sa place.")
        montrer = bool(c.get("dossier"))
        if os.name == "nt":
            if montrer:
                subprocess.Popen(f'explorer /select,"{fichier}"')
            else:
                os.startfile(fichier)
        else:
            commande = ["open", "-R", str(fichier)] if montrer else ["open", str(fichier)]
            if sys.platform != "darwin":
                commande = ["xdg-open", str(dossier if montrer else fichier)]
            subprocess.Popen(commande)
        self.json({})


    def chercher_maj(self):
        import miseajour
        nouvelle = miseajour.derniere(VERSION)
        self.json({"version": VERSION, "nouvelle": nouvelle and {k: nouvelle[k] for k in ("version", "notes", "taille")}})

    def installer_maj(self):
        import extraction
        import miseajour
        with self.server.maj:
            if self.server.envois or self.server.biblio.occupee():
                raise extraction.Erreur("Une transcription est en cours. Attendez la fin avant de mettre à jour.")
            nouvelle = miseajour.derniere(VERSION)
            if not nouvelle:
                raise extraction.Erreur("Le logiciel est déjà à jour.")
            miseajour.lancer(miseajour.telecharger(nouvelle), RACINE, self.server.server_port)
        self.json({})
        self.wfile.flush()
        threading.Thread(target=quitter, args=(self.server,), daemon=True).start()


def quitter(serveur):
    time.sleep(1)  # le temps que la fenêtre reçoive la réponse
    with serveur.biblio.verrou:
        os._exit(0)


ID = r"([0-9a-f]{12})"
ROUTES = [
    ("GET", r"/", Requete.page_accueil),
    ("GET", r"/interface/([\w-]+\.(?:css|js|ico))", Requete.fichier_interface),
    ("GET", r"/api/presence", Requete.presence),
    ("GET", r"/api/evenements", Requete.evenements),
    ("GET", rf"/api/livres/{ID}", Requete.lire_livre),
    ("POST", r"/api/livres", Requete.creer_livre),
    ("PATCH", rf"/api/livres/{ID}", Requete.modifier_livre),
    ("DELETE", rf"/api/livres/{ID}", Requete.supprimer_livre),
    ("PATCH", rf"/api/livres/{ID}/pages", Requete.modifier_pages),
    ("POST", rf"/api/livres/{ID}/word", Requete.creer_word),
    ("PUT", r"/api/videos", Requete.ajouter),
    ("PATCH", rf"/api/videos/{ID}", Requete.modifier_video),
    ("DELETE", rf"/api/videos/{ID}", Requete.supprimer_video),
    ("POST", rf"/api/videos/{ID}/arreter", Requete.arreter),
    ("POST", r"/api/lancer", Requete.lancer),
    ("POST", r"/api/ouvrir", Requete.ouvrir),
    ("POST", r"/api/mise-a-jour/chercher", Requete.chercher_maj),
    ("POST", r"/api/mise-a-jour/installer", Requete.installer_maj),
    ("GET", rf"/api/images/{ID}/(images_[0-9a-f]{{12}})/(page_[\w.]+\.jpg)", Requete.image),
]


def version_ouverte(port):
    """Version du logiciel déjà ouvert sur ce port, ou None si c'est un autre programme."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/presence", timeout=15) as r:
            reponse = json.load(r)
            return reponse.get("version", 1) if reponse.get("application") == NOM else None
    except (OSError, ValueError):
        return None


def ouvrir_fenetre(url):
    """Une vraie fenêtre, sans onglets ni barre d'adresse, avec Edge ou Chrome s'ils sont là."""
    if os.environ.get("LIVRE_VERS_WORD_SANS_FENETRE"):
        return
    candidats = []
    for variable in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData"):
        base = os.environ.get(variable)
        if base:
            candidats += [Path(base) / "Microsoft/Edge/Application/msedge.exe",
                          Path(base) / "Google/Chrome/Application/chrome.exe"]
    candidats += [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                  Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")]
    for navigateur in candidats:
        if navigateur.is_file():
            subprocess.Popen(
                [str(navigateur), f"--app={url}", "--window-size=1240,860"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return
    webbrowser.open(url)


def attendre_fermeture(serveur):
    """Quitte peu après la fermeture de la fenêtre, une fois les transcriptions finies."""
    while True:
        time.sleep(5)
        inactif = time.monotonic() - serveur.derniere_activite
        if serveur.fenetres == 0 and not serveur.envois and inactif > 45 and not serveur.biblio.occupee():
            with serveur.biblio.verrou:
                os._exit(0)


def main():
    import extraction

    RACINE.mkdir(parents=True, exist_ok=True)
    # Le port est réservé avant d'ouvrir la bibliothèque : lancé deux fois de suite, le logiciel ne
    # s'ouvre qu'une fois, et la deuxième fenêtre attend la première.
    for port in range(PORT, PORT + 20):
        try:
            serveur = Serveur(port)
            break
        except OSError:
            ouverte = version_ouverte(port)
            if ouverte is not None and ouverte != VERSION:
                # Deux versions ne doivent jamais écrire dans la même bibliothèque.
                raise extraction.Erreur(
                    "Une autre version du logiciel est encore ouverte. Fermez sa fenêtre, "
                    "attendez une minute, puis relancez « Livre vers Word »."
                )
            if ouverte:
                return ouvrir_fenetre(f"http://127.0.0.1:{port}/")
    else:
        raise RuntimeError("aucun port libre")
    if sys.stdout is None:  # lancé sans fenêtre noire sous Windows
        sys.stdout = sys.stderr = open(RACINE / "journal.txt", "w", encoding="utf-8", buffering=1)
    from bibliotheque import Bibliotheque

    serveur.biblio = Bibliotheque(RACINE)
    threading.Thread(target=attendre_fermeture, args=(serveur,), daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    print(f"Livre vers Word est ouvert : {url}")
    ouvrir_fenetre(url)
    try:
        serveur.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        # Sans fenêtre noire, une erreur au démarrage passerait inaperçue.
        if os.name == "nt":
            import ctypes
            prevu = type(e).__name__ == "Erreur"
            texte = str(e) if prevu else (
                f"Le logiciel n'a pas pu s'ouvrir.\nRelancez « 1 - Installer ».\n\n{e}"
            )
            ctypes.windll.user32.MessageBoxW(None, texte, "Livre vers Word", 0x10)
        raise
