# Livre vers Word

Un logiciel pour Windows qui transforme les pages d'un livre, filmées ou photographiées, en document Word.

- Vidéos (MP4, MOV…), photos (JPEG, PNG, HEIC) et PDF.
- Pages remises dans l'ordre, doublons fusionnés, conflits à trancher comme dans git.
- Mots douteux surlignés, fautes de lecture évidentes corrigées, dictionnaire propre à chaque livre.
- Notes à astérisque placées entre parenthèses, à côté de leur mot.
- La lecture se fait sur l'ordinateur : le logiciel n'envoie ni vos images ni vos textes.

## Installer

1. Téléchargez `Livre-vers-Word.zip` dans la [dernière version](https://github.com/clemlkc/livre-vers-word/releases/latest).
2. Clic droit sur le fichier, « Extraire tout ».
3. Suivez `LISEZ-MOI.txt`, écrit pour une personne non technique.

Ensuite, « Rechercher une mise à jour », dans le logiciel, installe les nouvelles versions. GitHub n'est contacté que lors de ce clic.

## Publier une version

1. Augmenter `VERSION` dans `programme/application.py`.
2. Valider, puis créer l'archive : `git archive --format=zip --prefix="Livre vers Word/" -o Livre-vers-Word.zip HEAD`
3. Publier : `gh release create v<VERSION> Livre-vers-Word.zip --notes "..."`

L'étiquette doit être `v` suivi du même nombre que `VERSION`.
