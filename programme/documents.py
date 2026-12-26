"""Photos (JPEG, PNG, HEIC) et PDF -> une image par page, comme le fait `extraction` pour une vidéo."""

import threading

import cv2
import numpy as np

import extraction
import lecture_locale
from extraction import Erreur

PHOTOS = {".jpg", ".jpeg", ".png", ".heic", ".heif"}
COTE_PHOTO = 2600  # pixels : assez pour lire une page, sans garder des images énormes
COTE_PDF = 2200

_pdfium = threading.Lock()  # PDFium ne supporte pas deux lectures à la fois


def importer(module):
    try:
        return __import__(module)
    except ImportError:
        raise Erreur("Il manque un composant. Relancez « 1 - Installer », puis réessayez.") from None


def en_couleurs(image):
    """Image Pillow -> tableau OpenCV, fond transparent rendu blanc."""
    from PIL import Image

    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        image = image.convert("RGBA")
        fond = Image.new("RGBA", image.size, "white")
        image = Image.alpha_composite(fond, image)
    return cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)


def ouvrir_photo(chemin):
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = 400_000_000  # les téléphones vont jusqu'à 200 mégapixels
    if chemin.suffix.lower() in (".heic", ".heif"):
        importer("pillow_heif").register_heif_opener()
    with Image.open(chemin) as image:
        image = ImageOps.exif_transpose(image)
        image.thumbnail((COTE_PHOTO, COTE_PHOTO))
        return en_couleurs(image)


def enregistrer(image, dossier, rang, source):
    nom = f"page_{rang:04d}.jpg"
    (dossier / nom).write_bytes(extraction.encoder(image))
    return {"image": nom, "t": rang, "nettete": extraction.nettete(image), "entiere": True,
            "alertes": [], "source": source}


def extraire_photos(photos, dossier, suivi):
    """`photos` : [(chemin, nom d'origine)]. Renvoie les fiches et les noms des photos illisibles."""
    dossier.mkdir(parents=True, exist_ok=True)
    fiches, illisibles = [], []
    for i, (chemin, nom) in enumerate(photos):
        suivi("images", i / len(photos))
        try:
            image = ouvrir_photo(chemin)
        except Erreur:
            raise
        except Exception:  # une photo abîmée ne doit pas faire perdre les autres
            illisibles.append(nom)
            continue
        fiches.append(enregistrer(image, dossier, i + 1, nom))
    if not fiches:
        raise Erreur("Aucune de ces photos n'a pu être ouverte. Les fichiers sont peut-être abîmés.")
    mediane = float(np.median([f["nettete"] for f in fiches]))
    for f in fiches:
        if len(fiches) > 2 and f["nettete"] < 0.2 * mediane:
            f["alertes"].append("image floue")
    return fiches, illisibles


def extraire_pdf(chemin, nom, dossier, suivi):
    pdfium = importer("pypdfium2")
    dossier.mkdir(parents=True, exist_ok=True)
    fiches = []
    with _pdfium:
        try:
            pdf = pdfium.PdfDocument(str(chemin))
        except pdfium.PdfiumError as e:
            if "password" in str(e).lower():
                raise Erreur("Ce PDF est protégé par un mot de passe. Enregistrez-en une copie sans mot de passe.")
            raise Erreur("Impossible d'ouvrir ce PDF. Le fichier est peut-être abîmé ou incomplet.")
        total = len(pdf)
    try:
        for i in range(total):
            suivi("images", i / total)
            with _pdfium:
                page = pdf[i]
                echelle = COTE_PDF / max(page.get_size())
                image = en_couleurs(page.render(scale=echelle).to_pil())
                page.close()
            fiches.append(enregistrer(image, dossier, i + 1, f"{nom}, page {i + 1}"))
    finally:
        with _pdfium:
            pdf.close()
    if not fiches:
        raise Erreur("Ce PDF ne contient aucune page.")
    return fiches




def lire(image):
    """Lit l'image et la remet à l'endroit si besoin : (pages, image tournée ou None).

    Un téléphone tenu à plat au-dessus d'un livre se trompe souvent de sens.
    """
    droite, tournee, reperees = lecture_locale.mettre_a_l_endroit(image)
    pages = lecture_locale.analyser(droite, reperees)
    return pages, droite if tournee and pages else None
