"""Mise à jour depuis GitHub.

Le logiciel télécharge la nouvelle version, puis se ferme : des fichiers ouverts ne se remplacent pas
sous Windows. Ce même fichier, lancé à part, remplace alors le programme et le rouvre. En cas
d'échec, l'ancienne version est remise en place. N'utilise que Python lui-même.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

DEPOT = "clemlkc/livre-vers-word"
API = os.environ.get("LIVRE_VERS_WORD_API") or "https://api.github.com"
FICHIERS = os.environ.get("LIVRE_VERS_WORD_API") or "https://github.com"
TAILLE_MAXI = 100_000_000
DOSSIER = Path(__file__).resolve().parent.parent  # contient « programme » et la notice


def erreur(texte):
    from extraction import Erreur
    return Erreur(texte)


def demander(url):
    # Rien d'autre que cette demande n'est envoyé : ni livre, ni nom, ni identifiant.
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "livre-vers-word"}), timeout=20)


def derniere(actuelle):
    """La version publiée si elle est plus récente que `actuelle`, sinon None."""
    try:
        with demander(f"{API}/repos/{DEPOT}/releases/latest") as r:
            publiee = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise erreur("Aucune version n'est publiée sur GitHub pour l'instant.")
        if e.code in (403, 429):
            raise erreur("GitHub reçoit trop de demandes. Réessayez dans une heure.")
        raise erreur("GitHub ne répond pas correctement. Réessayez plus tard.")
    except (OSError, ValueError):
        raise erreur("Impossible de joindre GitHub. Vérifiez la connexion Internet, puis réessayez.")
    numero = re.fullmatch(r"v(\d+)", publiee.get("tag_name", ""))
    if not numero or int(numero[1]) <= actuelle:
        return None
    for f in publiee.get("assets", []):
        if f["name"].endswith(".zip") and f["browser_download_url"].startswith(f"{FICHIERS}/{DEPOT}/releases/download/"):
            return {
                "version": int(numero[1]), "notes": (publiee.get("body") or "").strip()[:3000],
                "taille": f["size"], "url": f["browser_download_url"], "empreinte": f.get("digest") or "",
            }
    raise erreur("La nouvelle version est incomplète sur GitHub. Réessayez plus tard.")


def telecharger(nouvelle):
    """Télécharge et contrôle la nouvelle version ; renvoie le dossier où elle est décompressée."""
    if (DOSSIER / ".git").exists():
        raise erreur("Ce dossier est géré par git : mettez-le à jour avec « git pull ».")
    try:
        (DOSSIER / "essai.tmp").write_text("")
        (DOSSIER / "essai.tmp").unlink()
    except OSError:
        raise erreur("Le dossier du logiciel est protégé. Installez la nouvelle version à la main.")
    travail = Path(tempfile.mkdtemp(prefix="livre-vers-word-"))
    try:
        with demander(nouvelle["url"]) as r:
            donnees = r.read(TAILLE_MAXI + 1)
    except OSError:
        raise erreur("Le téléchargement s'est interrompu. Vérifiez la connexion, puis réessayez.")
    if nouvelle["empreinte"] != "sha256:" + hashlib.sha256(donnees).hexdigest():
        raise erreur("Le fichier reçu est abîmé. Réessayez.")
    archive = travail / "nouvelle.zip"
    archive.write_bytes(donnees)
    try:
        with zipfile.ZipFile(archive) as z:
            z.extractall(travail)
    except zipfile.BadZipFile:
        raise erreur("Le fichier reçu est abîmé. Réessayez.")
    source = travail / "Livre vers Word"
    for nom in ("application.py", "miseajour.py", "requirements.txt"):
        if not (source / "programme" / nom).is_file():
            raise erreur("La nouvelle version est incomplète. Réessayez plus tard.")
    return source


def lancer(source, racine, port):
    """Démarre l'installation dans un programme à part, qui attend la fermeture de celui-ci."""
    detache = {"creationflags": 0x00000008 | 0x00000200} if os.name == "nt" else {"start_new_session": True}
    subprocess.Popen(
        [sys.executable, str(source / "programme" / "miseajour.py"), str(source), str(DOSSIER), str(racine), str(port)],
        cwd=source, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **detache,
    )


# ------------------------------------------------------------ programme à part

def attendre_fermeture(port):
    for _ in range(120):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/presence", timeout=2):
                pass
        except OSError:
            return time.sleep(1)
        time.sleep(0.5)
    raise RuntimeError("l'ancienne version ne s'est pas fermée")


def copier(noms, source, cible):
    """Copie ces fichiers par-dessus ; un antivirus peut en tenir un quelques instants."""
    for relatif in noms:
        f = source / relatif
        if not f.is_file():
            continue
        destination = cible / relatif
        destination.parent.mkdir(parents=True, exist_ok=True)
        for essai in range(10):
            try:
                shutil.copy2(f, destination)
                break
            except PermissionError:
                if essai == 9:
                    raise
                time.sleep(0.5)


def composants(dossier, journal):
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--only-binary", ":all:",
         "--no-binary", "antlr4-python3-runtime", "-r", str(dossier / "programme" / "requirements.txt")],
        check=True, stdin=subprocess.DEVNULL, stdout=journal, stderr=journal,
        creationflags=0x08000000 if os.name == "nt" else 0,
    )


def installer(source, cible, port, journal):
    attendre_fermeture(port)
    ancienne = source.parent / "ancienne"
    # Seuls les fichiers du logiciel sont touchés, quoi que contienne le dossier.
    noms = [f.relative_to(source) for f in sorted(source.rglob("*")) if f.is_file() and "__pycache__" not in f.parts]
    copier(noms, cible, ancienne)
    lu = [(d / "programme" / "requirements.txt").read_text("utf-8") for d in (cible, source)]
    try:
        copier(noms, source, cible)
        if lu[0] != lu[1]:
            composants(cible, journal)
        # Le nouveau programme se charge-t-il ?
        subprocess.run(
            [sys.executable, "-c", "import application, bibliotheque"], cwd=cible / "programme",
            check=True, stdin=subprocess.DEVNULL, stdout=journal, stderr=journal,
        )
    except Exception:
        copier(noms, ancienne, cible)
        if lu[0] != lu[1]:
            composants(cible, journal)
        raise


def main():
    source, cible, racine, port = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4])
    with open(racine / "mise a jour.txt", "w", encoding="utf-8", buffering=1) as journal:
        try:
            installer(source, cible, port, journal)
            journal.write("Mise à jour réussie.\n")
        except Exception:
            traceback.print_exc(file=journal)
    # La fenêtre est restée ouverte : elle se recharge seule quand le logiciel répond de nouveau.
    detache = {"creationflags": 0x00000008 | 0x00000200} if os.name == "nt" else {"start_new_session": True}
    subprocess.Popen(
        [sys.executable, "application.py"], cwd=cible / "programme",
        env={**os.environ, "LIVRE_VERS_WORD_SANS_FENETRE": "1", "LIVRE_VERS_WORD": str(racine), "LIVRE_VERS_WORD_PORT": str(port)},
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **detache,
    )


if __name__ == "__main__":
    main()
