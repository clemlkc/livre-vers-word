"""Mise en page de la transcription dans un document Word, sans rien y ajouter."""

import re

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

POLICE = "Georgia"  # présente sur tous les Windows
ACCENT = RGBColor(0x7A, 0x2E, 0x2E)
GRIS = RGBColor(0x66, 0x66, 0x66)
LANGUES = {"fr": "fr-FR", "en": "en-US", "es": "es-ES", "de": "de-DE", "it": "it-IT", "pt": "pt-PT"}


def element(nom, **attributs):
    e = OxmlElement(nom)
    for cle, valeur in attributs.items():
        e.set(qn("w:" + cle), str(valeur))
    return e


def style(doc, nom, base="Normal", taille=11, gras=False, italique=False, couleur=None,
          centre=False, avant=0, apres=0, solidaire=False):
    styles = doc.styles
    s = styles[nom] if nom in styles else styles.add_style(nom, WD_STYLE_TYPE.PARAGRAPH)
    s.base_style = styles[base] if base else None
    s.font.name, s.font.size, s.font.bold, s.font.italic = POLICE, Pt(taille), gras, italique
    polices = s.element.get_or_add_rPr().get_or_add_rFonts()
    for attribut in list(polices.attrib):
        if "Theme" in attribut:  # sinon la police du thème l'emporte
            del polices.attrib[attribut]
    for zone in ("ascii", "hAnsi", "cs", "eastAsia"):
        polices.set(qn("w:" + zone), POLICE)
    if couleur is not None:
        s.font.color.rgb = couleur
    f = s.paragraph_format
    f.space_before, f.space_after = Pt(avant), Pt(apres)
    f.first_line_indent = Cm(0)
    f.keep_with_next = solidaire
    if centre:
        f.alignment = WD_ALIGN_PARAGRAPH.CENTER
    return s


def preparer_styles(doc, langue):
    normal = style(doc, "Normal", base=None)
    normal.paragraph_format.line_spacing = 1.35
    normal.paragraph_format.widow_control = True
    normal.element.get_or_add_rPr().append(element("w:lang", val=LANGUES.get(langue, langue)))

    corps = style(doc, "Texte du livre")
    corps.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    corps.paragraph_format.first_line_indent = Cm(0.7)
    style(doc, "Premier paragraphe", base="Texte du livre")

    chapitre = style(doc, "Heading 1", taille=22, couleur=ACCENT, centre=True, avant=80, apres=10, solidaire=True)
    chapitre.paragraph_format.page_break_before = True
    style(doc, "Sous-titre de chapitre", taille=14, italique=True, couleur=GRIS, centre=True, apres=8, solidaire=True)
    style(doc, "Heading 2", taille=14, gras=True, couleur=ACCENT, centre=True, avant=22, apres=10, solidaire=True)
    style(doc, "Séparation", taille=12, couleur=ACCENT, centre=True, avant=12, apres=12)


def ecrire(paragraphe, texte):
    """Ajoute le texte en rendant *italique* et ~~barré~~."""
    for morceau in re.split(r"((?<![\w*»”!?.,…(])\*(?=[\w«“])[^*]*[^*\s]\*(?![\w*])|~~.+?~~)", texte):
        if len(morceau) > 2 and morceau[0] == morceau[-1] == "*":
            paragraphe.add_run(morceau[1:-1]).italic = True
        elif len(morceau) > 4 and morceau.startswith("~~") and morceau.endswith("~~"):
            paragraphe.add_run(morceau[2:-2]).font.strike = True
        elif morceau:
            paragraphe.add_run(morceau)


def chemin_libre(dossier, titre):
    """Nom de fichier autorisé par Windows, sans jamais écraser un document déjà corrigé."""
    nom = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", titre)
    nom = " ".join(nom.split())[:80].rstrip(" .") or "Livre"
    chemin, n = dossier / f"{nom}.docx", 2
    while chemin.exists():
        chemin, n = dossier / f"{nom} ({n}).docx", n + 1
    return chemin


def creer(chemin, blocs, langue="fr"):
    """blocs : liste de textes balisés (« # » chapitre, « ## » sous-titre, « ### » intertitre)."""
    doc = Document()
    preparer_styles(doc, langue)
    doc.core_properties.title = doc.core_properties.author = doc.core_properties.comments = ""

    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin = section.right_margin = Cm(3)
    section.top_margin = section.bottom_margin = Cm(2.8)
    # Coupure automatique des mots : évite les grands blancs du texte justifié.
    reglages = doc.settings.element
    zoom = reglages.find(qn("w:zoom"))
    if zoom is not None and zoom.get(qn("w:percent")) is None:
        zoom.set(qn("w:percent"), "100")
    suivant = reglages.find(qn("w:characterSpacingControl"))
    coupure = element("w:autoHyphenation", val="true")
    defaut = reglages.find(qn("w:defaultTabStop"))
    if defaut is not None:
        defaut.addnext(coupure)
    elif suivant is not None:
        suivant.addprevious(coupure)

    debut = True
    for i, bloc in enumerate(blocs):
        if bloc.startswith("### "):
            ecrire(doc.add_paragraph(style="Heading 2"), bloc[4:])
        elif bloc.startswith("## "):
            ecrire(doc.add_paragraph(style="Sous-titre de chapitre"), bloc[3:])
        elif bloc.startswith("# "):
            p = doc.add_paragraph(style="Heading 1")
            ecrire(p, bloc[2:])
            if i == 0:
                p.paragraph_format.page_break_before = False
        elif bloc == "* * *":
            doc.add_paragraph("*  *  *", style="Séparation")
        else:
            p = doc.add_paragraph(style="Premier paragraphe" if debut else "Texte du livre")
            if debut:
                p.paragraph_format.space_before = Pt(18 if i else 0)
            ecrire(p, bloc)
            debut = False
            continue
        debut = True
    doc.save(chemin)
