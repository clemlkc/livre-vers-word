"""Vidéo d'un livre dont on tourne les pages -> une image nette par page."""

import cv2
import numpy as np

import lecture_locale

ROTATIONS = {
    90: cv2.ROTATE_90_CLOCKWISE,
    180: cv2.ROTATE_180,
    270: cv2.ROTATE_90_COUNTERCLOCKWISE,
}


class Erreur(Exception):
    """Problème à montrer tel quel à l'utilisateur."""


def reduire(image, cote):
    h, l = image.shape[:2]
    echelle = cote / max(h, l)
    if echelle >= 1:
        return image
    return cv2.resize(image, None, fx=echelle, fy=echelle, interpolation=cv2.INTER_AREA)


def nettete(image):
    gris = cv2.cvtColor(reduire(image, 1280), cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gris, cv2.CV_64F).var())


def lire_images(video, ips, avancement=lambda fraction: None):
    """Produit (temps en secondes, image) environ `ips` fois par seconde."""
    capture = cv2.VideoCapture(str(video), cv2.CAP_FFMPEG)
    if not capture.isOpened():
        capture = cv2.VideoCapture(str(video))
    if not capture.isOpened():
        raise Erreur("Impossible d'ouvrir cette vidéo. Le fichier est peut-être abîmé ou incomplet.")
    ips_video = capture.get(cv2.CAP_PROP_FPS) or 30
    total = capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0
    pas = max(1, round(ips_video / ips))
    numero = 0
    try:
        while capture.grab():
            if numero % pas == 0:
                avancement(min(1.0, numero / total) if total > 0 else 0.0)
                ok, image = capture.retrieve()
                if ok:
                    yield numero / ips_video, image
            numero += 1
    finally:
        capture.release()


def vignette(image):
    gris = cv2.cvtColor(reduire(image, 320), cv2.COLOR_BGR2GRAY)
    return cv2.GaussianBlur(gris, (5, 5), 0).astype(np.float32)


def ecart(a, b, marge=16):
    """Différence moyenne entre deux vignettes, une fois compensé le tremblement de la main."""
    fenetre = cv2.createHanningWindow(a.shape[::-1], cv2.CV_32F)
    # Copies : phaseCorrelate applique la fenêtre directement sur ses entrées.
    (dx, dy), _ = cv2.phaseCorrelate(a.copy(), b.copy(), fenetre)
    if max(abs(dx), abs(dy)) <= marge:
        a = cv2.warpAffine(a, np.float32([[1, 0, dx], [0, 1, dy]]), a.shape[::-1])
        a, b = a[marge:-marge, marge:-marge], b[marge:-marge, marge:-marge]
    return float(np.abs(a - b).mean())


def reperer_passages_stables(video, ips, seuil, duree_min, avancement=lambda fraction: None):
    """Repère les moments où la page est immobile : [(début, fin)], et le seuil utilisé."""
    temps, vignettes = [], []
    for t, image in lire_images(video, ips, avancement):
        temps.append(t)
        vignettes.append(vignette(image))
    if len(vignettes) < 2:
        raise Erreur("Vidéo vide ou illisible.")

    mouvements = [ecart(a, b) for a, b in zip(vignettes, vignettes[1:])]
    if seuil is None:
        # Le 30e centile mesure le tremblement de fond ; tourner une page le dépasse nettement.
        seuil = float(np.clip(3 * np.percentile(mouvements, 30), 2.0, 8.0))

    passages, debut = [], 0
    for i in range(1, len(vignettes) + 1):
        # Second test : un glissement lent finit par montrer autre chose sans mouvement brusque.
        rupture = (
            i == len(vignettes)
            or mouvements[i - 1] > seuil
            or ecart(vignettes[i], vignettes[debut]) > 3 * seuil
        )
        if rupture:
            if temps[i - 1] - temps[debut] >= duree_min:
                passages.append((temps[debut], temps[i - 1]))
            debut = i
    return passages, seuil


def encre(gris):
    masque = cv2.adaptiveThreshold(
        gris, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 12
    )
    return masque > 0


def meme_page(a, b, seuil=0.6):
    """Vrai si les deux images montrent la même page : on les recale, puis on compare l'encre."""
    ga = cv2.cvtColor(reduire(a, 1000), cv2.COLOR_BGR2GRAY)
    gb = cv2.cvtColor(reduire(b, 1000), cv2.COLOR_BGR2GRAY)
    orb = cv2.ORB_create(3000)
    pa, da = orb.detectAndCompute(ga, None)
    pb, db = orb.detectAndCompute(gb, None)
    if da is None or db is None:
        return False
    paires = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(da, db)
    if len(paires) < 15:
        return False
    src = np.float32([pa[m.queryIdx].pt for m in paires])
    dst = np.float32([pb[m.trainIdx].pt for m in paires])
    H, _ = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
    if H is None:
        return False

    taille = (gb.shape[1], gb.shape[0])
    ea = cv2.warpPerspective(encre(ga).astype(np.uint8), H, taille) > 0
    zone = cv2.warpPerspective(np.ones_like(ga), H, taille) > 0
    if zone.mean() < 0.5:
        return False
    eb = encre(gb) & zone
    if min(ea.sum(), eb.sum()) < 200:
        return False
    noyau = np.ones((3, 3), np.uint8)
    large_a = cv2.dilate(ea.astype(np.uint8), noyau) > 0
    large_b = cv2.dilate(eb.astype(np.uint8), noyau) > 0
    communs = min((ea & large_b).sum() / ea.sum(), (eb & large_a).sum() / eb.sum())
    return communs > seuil


def choisir_image(candidats):
    """La plus nette du passage, en évitant si possible celles où le cadre coupe le texte."""
    candidats = sorted(candidats, key=lambda c: -c[1])
    for t, score, jpeg in candidats[:12]:
        if score < 0.5 * candidats[0][1]:
            break
        image = decoder(jpeg)
        if not lecture_locale.page_coupee(image):
            return t, score, image, True
    t, score, jpeg = candidats[0]
    return t, score, decoder(jpeg), False


def encoder(image, qualite=95):
    ok, donnees = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, qualite])
    if not ok:
        raise Erreur("Une image n'a pas pu être enregistrée.")
    return donnees.tobytes()


def decoder(jpeg):
    return cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)


def extraire(video, dossier, suivi=lambda etape, fraction: None, rotation=None,
             seuil=None, duree_min=0.2, ips=8):
    """Écrit les images dans `dossier` et renvoie une fiche par page, dans l'ordre de la vidéo.

    `suivi` reçoit l'étape ("recherche" ou "images") et son avancement de 0 à 1 ; il peut lever
    une exception pour interrompre le travail.
    """
    passages, seuil = reperer_passages_stables(
        video, ips, seuil, duree_min, lambda f: suivi("recherche", f)
    )
    if not passages:
        raise Erreur("Aucune page immobile dans cette vidéo. Marquez une pause sur chaque page.")

    dossier.mkdir(parents=True, exist_ok=True)
    for ancienne in dossier.glob("page_*.jpg"):
        ancienne.unlink()

    gardees = []
    derniere = None

    def conserver(candidats):
        nonlocal derniere
        t, score, image, entiere = choisir_image(candidats)
        if derniere is not None and meme_page(derniere, image):
            if (entiere, score) <= (gardees[-1]["entiere"], gardees[-1]["nettete"]):
                return
            (dossier / gardees.pop()["image"]).unlink()
        nom = f"page_{len(gardees) + 1:03d}_{int(t // 60):02d}m{t % 60:04.1f}s.jpg"
        (dossier / nom).write_bytes(encoder(image))  # cv2.imwrite gère mal les accents sous Windows
        gardees.append({"image": nom, "t": t, "nettete": score, "entiere": entiere, "alertes": []})
        derniere = image

    i, candidats = 0, []
    for t, image in lire_images(video, ips, lambda f: suivi("images", f)):
        while i < len(passages) and t > passages[i][1]:
            if candidats:
                conserver(candidats)
            i, candidats = i + 1, []
        if i == len(passages):
            break
        if t >= passages[i][0]:
            if rotation:
                image = cv2.rotate(image, ROTATIONS[rotation])
            candidats.append((t, nettete(image), encoder(image)))
            # Page laissée longtemps ouverte : on borne la mémoire.
            if len(candidats) > 60:
                candidats = sorted(candidats, key=lambda c: -c[1])[:30]
    if candidats:
        conserver(candidats)

    mediane = float(np.median([p["nettete"] for p in gardees]))
    intervalles = np.diff([p["t"] for p in gardees])
    for i, p in enumerate(gardees):
        if p["nettete"] < 0.4 * mediane:
            p["alertes"].append("image floue")
        if i < len(intervalles) and intervalles[i] > 1.8 * np.median(intervalles):
            p["alertes"].append(f"{intervalles[i]:.0f} s sans nouvelle page ensuite, page manquée ?")
    return gardees
