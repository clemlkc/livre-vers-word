"use strict";

const $ = (id) => document.getElementById(id);
const FORMATS = /\.(mp4|mov|m4v|avi|mkv|webm|mts|3gp|jpe?g|png|hei[cf]|pdf)$/i;
const PHOTOS = /\.(jpe?g|png|hei[cf])$/i;
const ETAPES = {
  video: [["recherche", "Recherche des pages"], ["images", "Choix des images"], ["lecture", "Lecture du texte"]],
  autre: [["images", "Préparation des pages"], ["lecture", "Lecture du texte"]],
};
const etapesDe = (v) => ETAPES[v.genre] || ETAPES.autre;

let etat = null;        // livres et vidéos, envoyés par le logiciel à chaque changement
let livreOuvert = null; // null : mon espace
let livre = null;       // pages du livre ouvert
let aOuvrir = null;     // livre tout juste créé, ouvert dès qu'il figure dans l'état reçu
let demande = 0;        // pour ignorer une réponse arrivée après un changement de livre
let document_ = null;   // dernier document Word créé dans cette vue
let envois = [];        // fichiers en cours de copie
let aReprendre = null;  // page dont on attend la nouvelle photo
let cochees = new Set();
let pageLue = null;     // page affichée dans le lecteur

function creer(balise, proprietes = {}, ...enfants) {
  const e = Object.assign(document.createElement(balise), proprietes);
  e.append(...enfants.filter((x) => x !== null));
  return e;
}

const pluriel = (n, mot) => `${n} ${mot}${n > 1 ? "s" : ""}`;
const nomLivre = (l) => l.titre || l.titre_trouve || "Livre sans titre";
const adresseImage = (id) => "/api/images/" + id.split("/").slice(0, 3).join("/");
const nomPage = (p) => (p.numero ? `Page ${p.numero}` : "Page sans numéro");

function taille(octets) {
  const mo = octets / 1e6;
  return mo >= 1000 ? `${(mo / 1000).toFixed(1).replace(".", ",")} Go` : `${Math.max(1, Math.round(mo))} Mo`;
}

/* ------------------------------------------------ échanges avec le logiciel */

function signaler(texte) {
  $("message-texte").textContent = texte;
  $("message").hidden = !texte;
  if (texte) $("message").scrollIntoView({ block: "nearest" });
}

async function api(methode, chemin, corps) {
  let reponse;
  try {
    reponse = await fetch("/api/" + chemin, {
      method: methode,
      headers: { "X-Livre": "1" },
      body: corps === undefined ? undefined : JSON.stringify(corps),
    });
  } catch {
    throw new Error("Le logiciel ne répond pas. Fermez cette fenêtre, puis relancez-le.");
  }
  const donnees = await reponse.json().catch(() => ({ erreur: "L'action n'a pas abouti. Réessayez." }));
  if (!reponse.ok || donnees.erreur) throw new Error(donnees.erreur);
  return donnees;
}

/* Exécute une action ; en cas d'échec, l'explique en haut de la page. */
async function agir(action) {
  try {
    signaler("");
    return await action();
  } catch (e) {
    signaler(e.message);
  }
}

const flux = new EventSource("/api/evenements");
flux.onmessage = (e) => {
  etat = JSON.parse(e.data);
  $("hors-ligne").hidden = true;
  afficher();
  ouvrirNouveau();
};
flux.onerror = () => { $("hors-ligne").hidden = false; };

/* ------------------------------------------------------------- navigation */

function ouvrir(id) {
  $("annonce").textContent = "";
  livreOuvert = id;
  livre = null;
  document_ = null;
  cochees.clear();
  signaler("");
  $("intervalle").value = "";
  afficher();
  scrollTo(0, 0);
}

async function creerLivre(videos) {
  aOuvrir = (await api("POST", "livres", { videos })).id;
  ouvrirNouveau();
}

function ouvrirNouveau() {
  if (!etat.livres.some((l) => l.id === aOuvrir)) return;
  ouvrir(aOuvrir);
  aOuvrir = null;
  $("titre").focus();
}

function afficher() {
  if (!etat) return;
  if (livreOuvert && !etat.livres.some((l) => l.id === livreOuvert)) {
    livreOuvert = null;
    livre = null;
  }
  $("chargement").hidden = true;
  $("vue").hidden = false;
  afficherEtagere();
  afficherEntete();
  afficherVideos();
  afficherPages();
}

function garderFocus(conteneur, remplir) {
  const cle = conteneur.contains(document.activeElement) ? document.activeElement.dataset.cle : null;
  remplir();
  if (cle) conteneur.querySelector(`[data-cle="${CSS.escape(cle)}"]`)?.focus();
}

function afficherEtagere() {
  const aClasser = etat.videos.filter((v) => !v.livre).length;
  $("aller-espace").replaceChildren(
    "Mon espace",
    creer("small", { textContent: aClasser ? `${pluriel(aClasser, "fichier")} à ranger` : "Aucun fichier à ranger" }),
  );
  $("aller-espace").toggleAttribute("aria-current", false);
  if (!livreOuvert) $("aller-espace").setAttribute("aria-current", "page");

  const signature = JSON.stringify([livreOuvert, etat.livres.map((l) => [l.id, nomLivre(l), l.pages, l.videos])]);
  if ($("liste-livres").dataset.signature !== signature) {
    $("liste-livres").dataset.signature = signature;
    garderFocus($("liste-livres"), () => $("liste-livres").replaceChildren(...etat.livres.map((l) => {
      const b = creer("button", { type: "button", onclick: () => ouvrir(l.id) }, nomLivre(l),
        creer("small", { textContent: `${pluriel(l.videos, "fichier")}, ${pluriel(l.pages, "page")}` }));
      b.dataset.cle = l.id;
      if (l.id === livreOuvert) b.setAttribute("aria-current", "page");
      return creer("li", {}, b);
    })));
  }

  const actives = etat.videos.filter((v) => v.etat === "encours" || v.etat === "attente")
    .sort((a, b) => (a.etat === "attente") - (b.etat === "attente"));
  $("file").hidden = !actives.length;
  $("liste-file").replaceChildren(...actives.map((v) => creer("li", {},
    v.nom,
    creer("span", { textContent: phraseEtat(v) }),
    v.etat === "encours" ? barre(v.fraction, `Avancement de ${v.nom}`) : null,
  )));
  $("theme").textContent = document.documentElement.dataset.theme === "sombre" ? "Passer en thème clair" : "Passer en thème sombre";
}

function afficherEntete() {
  const l = etat.livres.find((x) => x.id === livreOuvert);
  $("entete-espace").hidden = !!l;
  $("entete-livre").hidden = !l;
  $("fin-livre").hidden = !l;
  document.title = l ? `${nomLivre(l)}, Livre vers Word` : "Livre vers Word";
  if (!l) return;
  $("titre-vue").textContent = nomLivre(l);
  for (const champ of ["titre", "langue"]) {
    if (document.activeElement !== $(champ)) $(champ).value = l[champ];
  }
  $("titre").placeholder = l.titre_trouve || "Titre du livre";
  $("label-titre").textContent = !l.titre && l.titre_trouve ? "Titre du livre (lu en haut des pages, modifiable)" : "Titre du livre";
}

/* ----------------------------------------------------------------- vidéos */

function phraseEtat(v) {
  if (v.etat === "attente") return "En attente de son tour";
  if (v.etat === "erreur") return v.erreur;
  if (v.etat === "terminee") return `Transcrit, ${pluriel(v.images, "image")} de page${v.avis ? `. ${v.avis}` : ""}`;
  if (v.etat === "prete") return `${taille(v.taille)}, pas encore transcrit`;
  if (v.etape === "lecture") return `Lecture de la page ${Math.min(v.lues + 1, v.total)} sur ${v.total}`;
  return `${etapesDe(v).find(([cle]) => cle === v.etape)?.[1]} : ${Math.round(v.fraction * 100)} %`;
}

function barre(fraction, nom) {
  const p = creer("progress", { max: 1, value: fraction });
  p.setAttribute("aria-label", nom);
  return p;
}

const lignes = new Map(); // une ligne par vidéo, mise à jour sans être recréée

function ligneVideo(v) {
  let l = lignes.get(v.id);
  if (!l) {
    l = { li: creer("li", { className: "video" }), signature: "" };
    lignes.set(v.id, l);
  }
  const signature = JSON.stringify([
    v.etat, v.etape, v.erreur, v.livre, v.images * (v.etat === "terminee"), livreOuvert,
    etat.livres.map((x) => [x.id, nomLivre(x)]),
  ]);
  if (signature !== l.signature) {
    l.signature = signature;
    garderFocus(l.li, () => construireLigne(l, v));
  }
  l.etat.textContent = phraseEtat(v);
  if (l.barre) l.barre.value = v.fraction;
  if (l.case) l.case.checked = cochees.has(v.id);
  return l.li;
}

function construireLigne(l, v) {
  const active = v.etat === "encours" || v.etat === "attente";
  const bouton = (texte, cle, action, classe = "") => {
    const b = creer("button", { type: "button", textContent: texte, className: classe, onclick: () => agir(action) });
    b.dataset.cle = cle;
    b.setAttribute("aria-label", `${texte} : ${v.nom}`);
    return b;
  };

  l.etat = creer("p", { className: "video-etat" });
  l.barre = v.etat === "encours" ? barre(v.fraction, `Avancement de ${v.nom}`) : null;
  l.case = null;
  let nom = creer("p", { className: "video-nom", textContent: v.nom });
  if (!livreOuvert) {
    l.case = creer("input", { type: "checkbox", onchange: () => {
      l.case.checked ? cochees.add(v.id) : cochees.delete(v.id);
      afficherVideos();
    } });
    l.case.dataset.cle = "case";
    nom = creer("p", { className: "video-nom" }, creer("label", {}, l.case, v.nom));
  }

  let etapes = null;
  if (v.etat === "encours") {
    const rang = etapesDe(v).findIndex(([cle]) => cle === v.etape);
    etapes = creer("ol", { className: "etapes" }, ...etapesDe(v).map(([, texte], i) => {
      const li = creer("li", { textContent: texte, className: i < rang ? "faite" : "" });
      if (i < rang) li.append(creer("span", { className: "hors-ecran", textContent: " (fait)" }));
      if (i === rang) li.setAttribute("aria-current", "step");
      return li;
    }));
  }

  const ranger = creer("select", { onchange: () => agir(async () => {
    const choix = ranger.value;
    if (choix === "nouveau") {
      await creerLivre([v.id]);
    } else {
      await api("PATCH", `videos/${v.id}`, { livre: choix || null });
      cochees.delete(v.id);
    }
  }) });
  ranger.dataset.cle = "ranger";
  ranger.setAttribute("aria-label", `Livre où ranger ${v.nom}`);
  ranger.append(
    new Option("À ranger", "", false, !v.livre),
    ...etat.livres.map((x) => new Option(nomLivre(x), x.id, false, x.id === v.livre)),
    new Option("Nouveau livre", "nouveau"),
  );

  const transcrire = () => api("POST", "lancer", { videos: [v.id] });
  const lancer = v.etat !== "terminee" ? transcrire : () => confirmer(
    "Transcrire à nouveau ce fichier ?",
    `Le texte de « ${v.nom} » sera relu depuis le début. Les corrections faites à la main sur ses pages et les conflits résolus seront perdus.`,
    "Transcrire à nouveau", transcrire,
  );
  l.li.className = `video ${v.etat}`;
  l.li.replaceChildren(
    creer("div", {}, nom, ...(etapes ? [etapes] : []), l.etat, l.barre),
    creer("div", { className: "video-actions" },
      ranger,
      active ? bouton("Arrêter", "action", () => api("POST", `videos/${v.id}/arreter`))
        : bouton({ prete: "Transcrire", erreur: "Réessayer", terminee: "Transcrire à nouveau" }[v.etat], "action", lancer),
      bouton("Retirer", "retirer", () => confirmer(
        "Retirer ce fichier ?",
        `« ${v.nom} » et son texte seront effacés du logiciel. Votre fichier d'origine n'est pas touché.`,
        "Retirer le fichier", () => api("DELETE", `videos/${v.id}`),
      ), "simple"),
    ),
  );
}

function ligneEnvoi(e) {
  if (!e.li) {
    e.etat = creer("p", { className: "video-etat" });
    e.barre = barre(0, `Ajout de ${e.nom}`);
    const annuler = creer("button", { type: "button", textContent: "Annuler l'ajout", onclick: () => {
      e.requete?.abort();
      envois = envois.filter((x) => x !== e);
      if (!e.requete) afficherVideos();
    } });
    annuler.setAttribute("aria-label", `Annuler l'ajout : ${e.nom}`);
    e.li = creer("li", { className: "video" },
      creer("div", {}, creer("p", { className: "video-nom", textContent: e.nom }), e.etat, e.barre),
      creer("div", { className: "video-actions" }, annuler));
  }
  e.etat.textContent = e.requete ? `Ajout en cours : ${Math.round(e.fraction * 100)} %` : "Ajout en attente";
  e.barre.value = e.fraction;
  if (e.requete && e.fichiers.length > 1) e.etat.textContent = `Ajout de la photo ${e.rang + 1} sur ${e.fichiers.length}`;
  return e.li;
}

function afficherVideos() {
  if (!etat) return;
  const videos = etat.videos.filter((v) => v.livre === livreOuvert);
  const enAjout = envois.filter((e) => e.livre === livreOuvert);
  for (const id of lignes.keys()) if (!etat.videos.some((v) => v.id === id)) lignes.delete(id);
  for (const id of cochees) if (!videos.some((v) => v.id === id)) cochees.delete(id);

  // On ne touche à la liste que si sa composition change : le focus et les menus ouverts restent en place.
  const voulues = [...videos.map(ligneVideo), ...enAjout.map(ligneEnvoi)];
  const liste = $("liste-videos");
  if (voulues.length !== liste.children.length || voulues.some((li, i) => li !== liste.children[i])) {
    liste.replaceChildren(...voulues);
  }

  const vide = !voulues.length;
  $("depot").classList.toggle("vide", vide);
  $("depot-texte").textContent = !vide ? "Déposez ici d'autres vidéos, photos ou PDF"
    : `Déposez ici les vidéos, photos ou PDF de ${livreOuvert ? "ce livre" : "vos livres"}`;

  const aFaire = videos.filter((v) => v.etat === "prete" || v.etat === "erreur");
  $("transcrire-tout").hidden = !aFaire.length;
  $("transcrire-tout").textContent = aFaire.length > 1 ? `Transcrire les ${aFaire.length} fichiers` : "Transcrire le fichier";
  $("transcrire-tout").onclick = () => agir(() => api("POST", "lancer", { videos: aFaire.map((v) => v.id) }));

  $("creer-avec").hidden = !!livreOuvert || !videos.length;
  $("creer-avec").disabled = !cochees.size;
  $("creer-avec").textContent = cochees.size
    ? `Créer un livre avec ${pluriel(cochees.size, "fichier")}` : "Cochez des fichiers pour créer un livre";
}

/* Les photos déposées ensemble forment un seul lot, dans l'ordre de leurs noms. */
function ajouter(liste, remplace = null) {
  const bons = [...liste].filter((f) => FORMATS.test(f.name))
    .sort((a, b) => a.name.localeCompare(b.name, "fr", { numeric: true }));
  const refuses = [...liste].filter((f) => !FORMATS.test(f.name)).map((f) => f.name);
  const photos = bons.filter((f) => PHOTOS.test(f.name));
  const groupes = bons.filter((f) => !PHOTOS.test(f.name)).map((f) => [f]);
  if (photos.length) groupes.push(photos);
  for (const fichiers of groupes) {
    envois.push({
      fichiers, remplace, livre: livreOuvert, rang: 0, fraction: 0, requete: null, id: null,
      nom: fichiers.length > 1 ? `${fichiers.length} photos` : fichiers[0].name,
    });
  }
  signaler(refuses.length ? `Ce ne sont ni des vidéos, ni des photos, ni des PDF : ${refuses.join(", ")}` : "");
  afficher();
  envoyerSuivant();
}

function envoyerSuivant() {
  const e = envois[0];
  if (!e || e.requete) return;
  const fichier = e.fichiers[e.rang];
  const requete = e.requete = new XMLHttpRequest();
  const parametres = new URLSearchParams({ nom: fichier.name });
  if (e.livre) parametres.set("livre", e.livre);
  if (e.id) parametres.set("lot", e.id);
  if (e.remplace) parametres.set("remplace", e.remplace);
  requete.open("PUT", `/api/videos?${parametres}`);
  requete.setRequestHeader("X-Livre", "1");
  requete.upload.onprogress = (p) => {
    e.fraction = (e.rang + p.loaded / p.total) / e.fichiers.length;
    afficherVideos();
  };
  requete.onabort = () => { e.annule = true; };
  requete.onloadend = () => {
    let reponse = {};
    try { reponse = JSON.parse(requete.responseText); } catch { /* réponse absente */ }
    if (requete.status === 200) {
      e.id = reponse.id;
    } else if (!e.annule) {
      signaler(`« ${fichier.name} » n'a pas été ajouté : ${reponse.erreur || "l'ajout a été interrompu."}`);
    }
    e.requete = null;
    if (!e.annule && ++e.rang < e.fichiers.length) return envoyerSuivant();
    envois = envois.filter((x) => x !== e);
    // Une page reprise est lue tout de suite : c'est elle qu'on attend.
    if (e.id && e.remplace && !e.annule) agir(() => api("POST", "lancer", { videos: [e.id] }));
    afficher();
    envoyerSuivant();
  };
  requete.send(fichier);
  afficherVideos();
}

/* ------------------------------------------------------------------ pages */

async function chargerPages() {
  const l = etat.livres.find((x) => x.id === livreOuvert);
  if (!l || livre?.version === l.version) return;
  const numero = ++demande;
  try {
    const recu = await api("GET", `livres/${l.id}`);
    if (numero !== demande || recu.id !== livreOuvert) return;
    livre = recu;
    afficherEntete();
    afficherPages();
    if ($("lecteur").open) actualiserLecteur();
    if ($("fusion").open) actualiserFusion();
  } catch (e) {
    if (numero === demande) signaler(e.message);
  }
}

function afficherPages() {
  $("section-pages").hidden = $("export").hidden = !livreOuvert;
  if (!livreOuvert) return;
  chargerPages();

  const pages = livre?.pages || [];
  const choisies = pages.filter((p) => p.incluse);
  const actives = etat.videos.some((v) => v.livre === livreOuvert && (v.etat === "encours" || v.etat === "attente"));
  $("choix").hidden = !pages.length;
  $("pages-vides").hidden = !!pages.length;
  $("pages-vides").textContent = !livre ? "Chargement des pages…"
    : livre.supprimees.length ? "Toutes les pages sont supprimées. Vous pouvez les récupérer ci-dessus."
    : actives ? "Les pages apparaîtront ici au fur et à mesure de leur lecture."
    : "Aucune page pour l'instant. Ajoutez une vidéo, des photos ou un PDF de ce livre, puis lancez la transcription.";

  const fusionnees = pages.reduce((n, p) => n + p.versions.length - 1, 0);
  $("resume-pages").textContent = !pages.length ? "" : [
    `${pluriel(choisies.length, "page")} dans le document sur ${pages.length}`,
    fusionnees ? `${pluriel(fusionnees, "doublon")} fusionné${fusionnees > 1 ? "s" : ""}` : "",
  ].filter(Boolean).join(", ");

  $("creer-word").disabled = !choisies.length || $("creer-word").dataset.occupe === "1";
  $("creer-word").textContent = $("creer-word").dataset.occupe === "1" ? "Création en cours…"
    : choisies.length ? `Créer le document Word (${pluriel(choisies.length, "page")})` : "Créer le document Word";
  $("ouvrir-document").hidden = $("montrer-document").hidden = !document_;
  $("export-etat").textContent = document_
    ? `« ${document_.fichier} » est prêt : ${pluriel(document_.pages, "page")}${document_.chapitres ? `, ${pluriel(document_.chapitres, "chapitre")}` : ""}.`
    : actives && pages.length ? "Une transcription est en cours : d'autres pages vont s'ajouter." : "";

  afficherARegler();
  afficherDictionnaire();
  afficherSupprimees();
  const grille = $("grille-pages");
  const signature = livre ? livreOuvert + livre.version : "";
  if (grille.dataset.signature === signature) return;
  grille.dataset.signature = signature;
  garderFocus(grille, () => grille.replaceChildren(...groupesPages(pages)));
}

/* Trois groupes, chacun dans l'ordre du livre : les pages sans numéro, ce qui reste à vérifier,
   puis ce qui est bon. */
function groupesPages(pages) {
  const cartes = cartesPages(pages);
  const groupe = (titre, classe, contenu) => (contenu.length ? [creer("section", { className: `groupe ${classe}` },
    creer("h3", { textContent: titre }), creer("ol", {}, ...contenu))] : []);
  const numerotees = pages.filter((p) => p.numero);
  const restantes = numerotees.filter((p) => p.a_verifier).length;
  const [sans] = groupe(`Sans numéro : ${pluriel(pages.length - numerotees.length, "page")}`, "sans-numero", cartes.sansNumero);
  sans?.firstChild.after(creer("p", { className: "aide", textContent: "Ouvrez une page pour indiquer son numéro. Sans numéro, elle reste entre ses voisines de prise de vue dans le document." }));
  return [
    ...(sans ? [sans] : []),
    ...groupe(restantes ? `À vérifier ou corriger : ${pluriel(restantes, "page")}` : "Pages manquantes", "a-verifier", cartes.aVerifier),
    ...groupe(`Valides : ${pluriel(numerotees.length - restantes, "page")}`, "valides", cartes.valides),
  ];
}

function cartesPages(pages) {
  const cartes = { sansNumero: [], aVerifier: [], valides: [] };
  const trous = new Map((livre?.manquantes || []).map(([a, b]) => [b + 1, [a, b]]));
  for (const p of pages) {
    if (trous.has(p.numero)) {
      const [a, b] = trous.get(p.numero);
      trous.delete(p.numero);
      cartes.aVerifier.push(creer("li", { className: "manque", textContent: a === b ? `Page ${a} manquante` : `Pages ${a} à ${b} manquantes` }));
    }
    const image = creer("img", { src: `${adresseImage(p.id)}?mini=1`, alt: "", width: 300, height: 400, loading: "lazy", draggable: false });
    const lire = creer("button", { type: "button", onclick: () => ouvrirPage(p.id) }, image);
    lire.setAttribute("aria-label", `Relire : ${nomPage(p)}`);
    lire.dataset.cle = "lire" + p.id;
    const case_ = creer("input", { type: "checkbox", checked: p.incluse, onchange: () => choisirPages([p.id], case_.checked) });
    case_.dataset.cle = "case" + p.id;
    const supprimer = creer("button", { type: "button", className: "simple", textContent: "Supprimer", onclick: () => supprimerPage(p) });
    supprimer.setAttribute("aria-label", `Supprimer : ${nomPage(p)}`);
    supprimer.dataset.cle = "supprimer" + p.id;
    const notes = [
      ...p.chapitres,
      p.deduit ? "numéro déduit" : "",
      p.versions.length > 1 ? `${p.versions.length} versions fusionnées` : "",
      p.conflit ? pluriel(nombreConflits(p), "conflit") : "",
      p.reprendre.length ? "à reprendre" : p.remarques.length ? "à relire" : "",
      p.suspects.length + p.passages.length ? `${pluriel(p.suspects.length + p.passages.length, "mot")} à vérifier` : "",
      p.corrections.length ? pluriel(p.corrections.length, "correction") + (p.corrections.length > 1 ? " automatiques" : " automatique") : "",
      p.validee && !p.a_verifier ? "validée par vous" : p.corrigee ? "corrigée" : "",
    ].filter(Boolean);
    const etatPage = p.a_verifier ? "a-verifier" : "valides";
    cartes[!p.numero ? "sansNumero" : p.a_verifier ? "aVerifier" : "valides"].push(creer("li", { className: `page ${etatPage}${p.incluse ? "" : " exclue"}` },
      lire,
      creer("label", {}, case_, p.numero ? creer("span", {}, creer("span", { className: "hors-ecran", textContent: "Page " }), String(p.numero)) : "Sans numéro"),
      ...notes.map((n) => creer("p", { textContent: n })), supprimer));
  }
  return cartes;
}

/* Pas de confirmation : la page reste en bas de la liste, d'où elle se récupère. */
async function supprimerPage(p) {
  const fait = await agir(async () => {
    await api("PATCH", `livres/${livreOuvert}/pages`, { action: "supprimer", page: p.id });
    document_ = null;
    return true;
  });
  if (fait) $("annonce").textContent = `${nomPage(p)} supprimée. Vous pouvez la récupérer en bas de la liste.`;
  return fait;
}

function afficherSupprimees() {
  const pages = livre?.supprimees || [];
  $("supprimees").hidden = !pages.length;
  $("titre-supprimees").textContent = `Pages supprimées : ${pages.length}`;
  garderFocus($("liste-supprimees"), () => $("liste-supprimees").replaceChildren(...pages.map((p) => {
    const recuperer = creer("button", { type: "button", textContent: "Récupérer", onclick: () => agir(async () => {
      await api("PATCH", `livres/${livreOuvert}/pages`, { action: "recuperer", page: p.id });
      document_ = null;
      $("annonce").textContent = `${nomPage(p)} récupérée.`;
    }) });
    recuperer.setAttribute("aria-label", `Récupérer : ${nomPage(p)}`);
    recuperer.dataset.cle = "recuperer" + p.id;
    return creer("li", {},
      creer("img", { src: `${adresseImage(p.id)}?mini=1`, alt: "", width: 48, height: 64, loading: "lazy" }),
      creer("p", {}, creer("strong", { textContent: nomPage(p) }), creer("span", { textContent: p.source })), recuperer);
  })));
}

function choisirPages(ids, incluses) {
  document_ = null;
  return agir(() => api("PATCH", `livres/${livreOuvert}/pages`, { action: "choisir", pages: ids, incluses }));
}

/* « 12-40, 55 » -> fonction qui dit si un numéro est demandé, ou null si ce n'est pas lisible. */
function lireIntervalle(texte) {
  const parties = texte.split(/[,;]/).map((x) => x.trim()).filter(Boolean);
  const bornes = parties.map((x) => x.match(/^(\d+)(?:\s*(?:-|à|–)\s*(\d+))?$/));
  if (!bornes.length || bornes.includes(null)) return null;
  const paires = bornes.map((m) => [Number(m[1]), Number(m[2] || m[1])].sort((a, b) => a - b));
  return (n) => paires.some(([a, b]) => n >= a && n <= b);
}

/* ---------------------------------------------------------------- lecteur */

/* Ordre suivi par « Page suivante » : celui de la grille à l'ouverture, pour qu'une page validée
   en cours de route ne fasse pas perdre le fil. */
let ordreLecture = [];
const rangLecture = (p) => ordreLecture.findIndex((id) => p.versions.some((v) => v.id === id));

const pageCourante = () => livre?.pages.find((p) => p.versions.some((v) => v.id === pageLue));

function ouvrirPage(id) {
  pageLue = id;
  $("lecteur-etat").textContent = "";
  remplirLecteur();
  if (!$("lecteur").open) {
    const rang = (p) => (!p.numero ? 0 : p.a_verifier ? 1 : 2);
    ordreLecture = [...livre.pages].sort((a, b) => rang(a) - rang(b)).map((p) => p.id);
    completerLecteur(pageCourante());
    $("lecteur").showModal();
  }
  document.querySelector(".lecteur-image").scrollTop = 0;
}

function remplirLecteur() {
  const p = pageCourante();
  pageLue = p.id;
  $("lecteur-contenu").value = p.texte;
  $("lecteur-contenu").scrollTop = 0;
  $("lecteur-contenu").setSelectionRange(0, 0);
  $("lecteur-numero").value = p.numero ?? "";
  $("lecteur-image").src = adresseImage(p.id);
  $("lecteur-image").alt = `Image de la ${nomPage(p).toLowerCase()}`;
  completerLecteur(p);
}

function completerLecteur(p) {
  const i = rangLecture(p);
  $("lecteur-titre").textContent = nomPage(p);
  $("lecteur-incluse").checked = p.incluse;
  $("page-precedente").disabled = i === 0;
  $("page-suivante").disabled = i === ordreLecture.length - 1;
  $("lecteur-valider").hidden = !p.validee && ![p.suspects, p.passages, p.remarques, p.reprendre].some((x) => x.length);
  $("lecteur-valider").textContent = p.validee ? "Remettre à vérifier" : "Valider la page";
  $("lecteur-remarques").replaceChildren(...p.remarques.map((r) => creer("li", { textContent: r[0].toUpperCase() + r.slice(1) })));
  $("lecteur-corrections").hidden = !p.corrections.length;
  $("liste-corrections").replaceChildren(...p.corrections.map(([lu, mot]) => {
    const annuler = creer("button", { type: "button", className: "simple", textContent: "Annuler", onclick: () => annulerCorrection(lu, mot) });
    annuler.setAttribute("aria-label", `Annuler la correction : remettre « ${lu} »`);
    return creer("li", {}, creer("p", {}, creer("del", { textContent: lu }), " devient ", creer("strong", { textContent: mot })), annuler);
  }));
  $("lecteur-separee").hidden = !p.separee;
  $("lecteur-gene").hidden = !p.reprendre.length;
  $("lecteur-gene-texte").textContent = `Page difficile à lire : ${p.reprendre.join(", ")}. Photographiez-la à nouveau si vous le pouvez.`;
  const tranchee = p.versions.some((v) => v.tranchee);
  $("versions-comparer").hidden = !p.conflit && !tranchee;
  $("versions-comparer").textContent = p.conflit ? `Résoudre ${pluriel(nombreConflits(p), "conflit")}` : "Comparer à nouveau les versions";
  surligner();
  $("lecteur-versions").hidden = p.versions.length < 2;
  $("liste-versions").replaceChildren(...p.versions.map((v, rang) => {
    const actions = [];
    const voir = creer("button", { type: "button", textContent: "Voir l'image", onclick: () => { $("lecteur-image").src = adresseImage(v.id); } });
    voir.setAttribute("aria-label", `Voir l'image de la version ${rang + 1}`);
    actions.push(voir);
    if (rang) {
      const garder = creer("button", { type: "button", textContent: "Garder cette version", onclick: () => modifierPage("garder", v.id) });
      const separer = creer("button", { type: "button", textContent: "Ce n'est pas la même page", onclick: () => modifierPage("separer", v.id) });
      garder.setAttribute("aria-label", `Garder la version ${rang + 1}`);
      separer.setAttribute("aria-label", `La version ${rang + 1} n'est pas la même page`);
      actions.push(garder, separer);
    }
    return creer("li", { className: "version" },
      creer("img", { src: `${adresseImage(v.id)}?mini=1`, alt: "", width: 48, height: 64 }),
      creer("p", { textContent: `${rang ? "" : "Version gardée. "}${v.source}${v.coupee ? ", page coupée au bord" : ""}` }),
      ...actions);
  }));
}

/* Le livre a changé pendant la lecture : on met à jour sans écraser une saisie en cours. */
function actualiserLecteur() {
  const p = pageCourante();
  if (!p) return $("lecteur").close();
  if (p.id !== pageLue) return remplirLecteur();
  if (document.activeElement !== $("lecteur-contenu")) $("lecteur-contenu").value = p.texte;
  if (document.activeElement !== $("lecteur-numero")) $("lecteur-numero").value = p.numero ?? "";
  completerLecteur(p);
}

async function modifierPage(action, page) {
  if (!await enregistrerPage()) return;
  try {
    await api("PATCH", `livres/${livreOuvert}/pages`, { action, page });
    document_ = null;
    $("lecteur-etat").textContent = { garder: "Version remplacée", separer: "Page séparée", reunir: "Page fusionnée", comparer: "Versions à comparer" }[action];
  } catch (e) {
    $("lecteur-etat").textContent = e.message;
  }
}

/* Enregistre ce qui a été modifié ; renvoie faux si la saisie est refusée. */
async function enregistrerPage() {
  const p = pageCourante();
  if (!p) return true;
  const corps = {};
  const texte = $("lecteur-contenu").value.split("\n").filter((l) => l.trim()).join("\n").trim();
  const numero = $("lecteur-numero").value ? Number($("lecteur-numero").value) : null;
  if (!$("lecteur-numero").validity.valid) {
    $("lecteur-etat").textContent = "Le numéro de page doit être un nombre entier positif.";
    return false;
  }
  if (texte !== p.texte.trim()) corps.texte = texte;
  if (numero !== p.numero) corps.numero = numero;
  if (!Object.keys(corps).length) return true;
  try {
    await api("PATCH", `livres/${livreOuvert}/pages`, { action: "corriger", page: p.id, ...corps });
    Object.assign(p, corps);
    document_ = null;
    $("lecteur-etat").textContent = "Correction enregistrée";
    return true;
  } catch (e) {
    $("lecteur-etat").textContent = e.message;
    return false;
  }
}

async function changerPage(pas) {
  const id = ordreLecture[rangLecture(pageCourante()) + pas];
  const suivante = livre.pages.find((p) => p.versions.some((v) => v.id === id));
  if (suivante && await enregistrerPage()) ouvrirPage(suivante.id);
}

async function fermerLecteur() {
  if (await enregistrerPage()) $("lecteur").close();
}

/* ------------------------------------------------- mots surlignés à vérifier */

/* Le texte est recopié derrière la zone de saisie, avec les mots douteux sur fond coloré. */
const proteger = (x) => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

function endroitsDouteux() {
  const p = pageCourante();
  if (!p) return [];
  const motifs = [
    ...p.passages.map(proteger),
    ...p.suspects.map((m) => `(?<![\\p{L}\\p{N}_])${proteger(m)}(?![\\p{L}\\p{N}_])`),
  ];
  if (!motifs.length) return [];
  return [...$("lecteur-contenu").value.matchAll(new RegExp(motifs.join("|"), "gu"))]
    .map((m) => ({ debut: m.index, fin: m.index + m[0].length, mot: m[0] }));
}

function surligner() {
  const texte = $("lecteur-contenu").value;
  const endroits = endroitsDouteux();
  const morceaux = [];
  let curseur = 0;
  for (const e of endroits) {
    morceaux.push(texte.slice(curseur, e.debut), creer("mark", { textContent: e.mot }));
    curseur = e.fin;
  }
  $("surlignage").replaceChildren(...morceaux, texte.slice(curseur) + "\n");
  $("surlignage").scrollTop = $("lecteur-contenu").scrollTop;
  $("douteux-suivant").hidden = $("douteux-juste").hidden = !endroits.length;
  $("douteux-nombre").textContent = endroits.length ? `${endroits.length} à vérifier` : "Aucun mot à vérifier";
  $("douteux-juste").disabled = !motSelectionne();
}

function motSelectionne() {
  const { selectionStart: a, selectionEnd: b } = $("lecteur-contenu");
  return endroitsDouteux().find((e) => a >= e.debut && b <= e.fin && (b > a || a > e.debut));
}

function allerAuSuivant() {
  const zone = $("lecteur-contenu");
  const endroits = endroitsDouteux();
  let i = endroits.findIndex((e) => e.debut >= zone.selectionEnd);
  if (i < 0) i = 0;
  zone.focus();
  zone.setSelectionRange(endroits[i].debut, endroits[i].fin);
  zone.scrollTop = $("surlignage").querySelectorAll("mark")[i].offsetTop - zone.clientHeight / 3;
  surligner();
}

/* Le mot d'origine était juste : il entre au dictionnaire du livre et n'est plus corrigé nulle part. */
async function annulerCorrection(lu, mot) {
  const p = pageCourante();
  if ($("lecteur-contenu").value !== p.texte) {
    // Une saisie est en cours : on l'enregistre, avec le mot remis à sa place.
    $("lecteur-contenu").value = $("lecteur-contenu").value.replace(
      new RegExp(`(?<![\\p{L}\\p{N}])${proteger(mot)}(?![\\p{L}\\p{N}])`, "gu"), () => lu);
    if (!await enregistrerPage()) return;
  }
  if (await marquer("mots_justes", [lu])) {
    $("lecteur-etat").textContent = `« ${lu} » est remis, et accepté dans tout le livre`;
    $("lecteur-contenu").focus();
  }
}

async function motJuste() {
  const e = motSelectionne();
  if (!e || !await enregistrerPage()) return;
  const p = pageCourante();
  if (!await marquer("mots_justes", [e.mot])) return;
  $("lecteur-etat").textContent = `« ${e.mot} » est accepté dans tout le livre`;
  const autre = (m) => m.toLowerCase() !== e.mot.toLowerCase();
  p.suspects = p.suspects.filter(autre);
  p.passages = p.passages.filter(autre);
  surligner();
  if (endroitsDouteux().length) allerAuSuivant();
}

/* ------------------------------------------------- dictionnaire du livre */

function afficherDictionnaire() {
  const mots = livre?.dictionnaire || [];
  $("ouvrir-dictionnaire").hidden = !livre?.pages.length;
  $("liste-mots").replaceChildren(...(mots.length ? mots.map(({ mot, pages }) => {
    const retirer = creer("button", { type: "button", textContent: "Retirer", onclick: async () => {
      if (!await marquer("retirer_mots", [mot])) return;
      $("dictionnaire-fermer").focus();
    } });
    retirer.setAttribute("aria-label", `Retirer « ${mot} » du dictionnaire`);
    return creer("li", {}, creer("p", {}, creer("strong", { textContent: mot }),
      creer("span", { textContent: pages ? pluriel(pages, "page") : "Absent du texte actuel" })), retirer);
  }) : [creer("li", { textContent: "Aucun mot pour l'instant. Dans une page, choisissez un mot surligné, puis « Ce mot est juste »." })]));
}

/* ------------------------------------------- à régler : conflits et reprises */

const nombreConflits = (p) => p.conflit.morceaux.filter(Array.isArray).length;
const marquer = (action, valeurs) => agir(async () => {
  await api("PATCH", `livres/${livreOuvert}/pages`, { action, valeurs });
  document_ = null;
  return true;
});

/* Ce qu'il reste à trancher : passages qui diffèrent, puis pages au même numéro. */
function aTrancher() {
  if (!livre) return [];
  const pages = new Map(livre.pages.map((p) => [p.id, p]));
  return [
    ...livre.pages.filter((p) => p.conflit && p.incluse).map((p) => ({ cle: p.id, page: p })),
    ...livre.memes_numeros.map((ids) => ({ cle: ids.join(), pages: ids.map((id) => pages.get(id)) })),
  ];
}

const pagesGenees = () => (livre?.pages || []).filter((p) => p.reprendre.length && p.incluse);

function demanderReprise(id) {
  aReprendre = id;
  $("fichier-reprise").click();
}

function afficherARegler() {
  const conflits = aTrancher();
  const genees = pagesGenees();
  const vides = livre?.sans_texte || [];
  const enCours = new Set(etat.videos.filter((v) => v.remplace && v.etat !== "terminee").map((v) => v.remplace));
  envois.forEach((e) => enCours.add(e.remplace));
  $("a-regler").hidden = !conflits.length && !genees.length && !vides.length;

  const signature = JSON.stringify([livreOuvert, livre?.version, [...enCours]]);
  const liste = $("liste-a-regler");
  if (liste.dataset.signature === signature) return;
  liste.dataset.signature = signature;

  const bouton = (texte, cle, action, nom, classe = "") => {
    const b = creer("button", { type: "button", textContent: texte, className: classe, onclick: action });
    b.dataset.cle = cle;
    b.setAttribute("aria-label", `${texte} : ${nom}`);
    return b;
  };
  const ligne = (id, titre, detail, garder, accepter) => creer("li", {},
    creer("img", { src: `${adresseImage(id)}?mini=1`, alt: "", width: 48, height: 64, loading: "lazy", draggable: false }),
    creer("p", {}, creer("strong", { textContent: titre }), creer("span", { textContent: detail })),
    ...(enCours.has(id) ? [creer("span", { textContent: "Nouvelle version en cours de lecture" })] : [
      bouton("Reprendre la page", "reprendre" + id, () => demanderReprise(id), titre),
      bouton(garder, "garder" + id, accepter, titre, "simple"),
    ]));

  garderFocus(liste, () => liste.replaceChildren(
    ...(conflits.length ? [creer("li", {},
      creer("p", {},
        creer("strong", { textContent: `${pluriel(conflits.length, "page")} en conflit` }),
        creer("span", { textContent: "Plusieurs versions existent et leur texte n'est pas le même. Choisissez la bonne, passage par passage." })),
      bouton("Résoudre les conflits", "conflits", () => ouvrirFusion(), "pages en conflit", "principal"))] : []),
    ...genees.map((p) => ligne(p.id, `${nomPage(p)} difficile à lire`,
      `${p.reprendre.join(", ")}. Photographiez-la à nouveau, puis ajoutez l'image.`.replace(/^./, (x) => x.toUpperCase()),
      "Garder telle quelle", () => marquer("accepter", [p.id]))),
    ...vides.map((v) => ligne(v.id, "Aucun texte lu", `${v.source}. L'image est peut-être trop floue.`,
      "Ce n'est pas une page", () => marquer("accepter", [v.id]))),
  ));
}

/* ------------------------------------------------- résolution des conflits */

let fusion = null; // conflit affiché : { cle, signature, choix }

function ouvrirFusion(cle) {
  fusion = null;
  $("fusion-etat").textContent = "";
  montrerConflit(aTrancher().find((c) => c.cle === cle) || aTrancher()[0]);
  $("fusion").showModal();
}

function montrerConflit(c) {
  if (!c) {
    $("fusion").close();
    return;
  }
  const signature = c.page ? c.page.conflit.signature : c.cle;
  if (fusion?.cle === c.cle && fusion.signature === signature) return titrerFusion(c);
  fusion = { cle: c.cle, signature, choix: [] };
  titrerFusion(c);
  $("fusion-corps").replaceChildren(...(c.page ? corpsPassages(c.page) : corpsNumeros(c.pages)));
  $("fusion-corps").scrollTop = 0;
  majChoix();
}

function titrerFusion(c) {
  const tous = aTrancher();
  const i = tous.findIndex((x) => x.cle === c.cle);
  $("fusion-titre").textContent = (c.page ? `${nomPage(c.page)} : ${pluriel(nombreConflits(c.page), "conflit")}`
    : `Deux textes différents portent le numéro ${c.pages[0].numero}`)
    + (tous.length > 1 ? ` (${i + 1} sur ${tous.length})` : "");
  $("fusion-passer").hidden = tous.length < 2;
}

/* Un paragraphe par ligne, sans les marques de titre qui ne servent qu'au logiciel. */
const enClair = (texte) => texte.replace(/\n\s*\n/g, "\n").replace(/(^|\n)#{1,3} /g, "$1");

const versionsDe = (variante, versions) => variante.versions
  .map((v) => `Version ${v + 1}, ${versions[v].source}`).join(" ; ");

function corpsPassages(p) {
  const { versions, morceaux } = p.conflit;
  const image = creer("img", { src: adresseImage(versions[0].id), alt: "Image de la version 1", width: 1080, height: 1920, draggable: false });
  const onglets = versions.map((v, i) => {
    const b = creer("button", { type: "button", textContent: `Image ${i + 1}`, title: v.source, onclick: () => voirImage(i) });
    b.setAttribute("aria-pressed", String(i === 0));
    return b;
  });
  const voirImage = (i) => {
    image.src = adresseImage(versions[i].id);
    image.alt = `Image de la version ${i + 1}`;
    onglets.forEach((b, k) => b.setAttribute("aria-pressed", String(k === i)));
  };

  let rang = 0;
  const texte = morceaux.map((m) => {
    if (!Array.isArray(m)) return creer("span", { textContent: enClair(m) });
    const i = rang++;
    const bloc = creer("fieldset", { className: "conflit" },
      creer("legend", { textContent: `Conflit ${i + 1}` }),
      ...m.map((variante, k) => {
        const radio = creer("input", { type: "radio", name: `conflit-${i}`, value: k, onchange: () => {
          fusion.choix[i] = k;
          voirImage(variante.versions[0]);
          majChoix();
          const suivant = [...document.querySelectorAll(".conflit")].find((b, n) => n > i && fusion.choix[n] === undefined);
          suivant?.scrollIntoView({ block: "nearest" });
        } });
        const lisible = enClair(variante.texte).trim();
        const vide = variante.texte.includes("\n") ? "Nouveau paragraphe"
          : m.some((v) => !v.texte.trim() && v.texte.includes("\n")) ? "Même paragraphe" : "Rien à cet endroit";
        return creer("label", {}, radio,
          creer("span", { className: lisible ? "variante" : "variante rien", textContent: lisible || vide }),
          creer("small", { textContent: versionsDe(variante, versions) }));
      }));
    return bloc;
  });
  return [
    creer("div", { className: "fusion-image" }, creer("div", { className: "onglets" }, ...onglets), image),
    creer("div", { className: "fusion-texte" }, ...texte),
  ];
}

function corpsNumeros(pages) {
  return pages.map((p) => {
    const garder = creer("button", { type: "button", textContent: "Garder seulement cette page", onclick: () => deciderNumero(async () => {
      await api("PATCH", `livres/${livreOuvert}/pages`, { action: "choisir", pages: pages.filter((x) => x !== p).map((x) => x.id), incluses: false });
    }) });
    return creer("div", { className: "fusion-page" },
      creer("p", { className: "aide", textContent: p.versions[0].source }), garder,
      creer("img", { src: adresseImage(p.id), alt: `Image de la page, ${p.versions[0].source}`, width: 1080, height: 1920, draggable: false }),
      creer("div", { className: "fusion-texte", textContent: p.texte }));
  });
}

async function deciderNumero(action) {
  try {
    await action();
    document_ = null;
    $("fusion-etat").textContent = "Choix enregistré";
  } catch (e) {
    $("fusion-etat").textContent = e.message;
  }
}

function majChoix() {
  const c = aTrancher().find((x) => x.cle === fusion.cle);
  if (!c) return;
  const valider = $("fusion-valider");
  if (!c.page) {
    $("fusion-tout").replaceChildren();
    valider.disabled = false;
    valider.textContent = "Garder les deux pages";
    valider.onclick = () => deciderNumero(() => api("PATCH", `livres/${livreOuvert}/pages`,
      { action: "distinguer", valeurs: c.pages.map((p) => p.id) }));
    return;
  }
  const total = nombreConflits(c.page);
  const faits = fusion.choix.filter((x) => x !== undefined).length;
  document.querySelectorAll(".conflit").forEach((b, i) => b.classList.toggle("tranche", fusion.choix[i] !== undefined));
  $("fusion-tout").replaceChildren(...c.page.conflit.versions.map((v, n) => creer("button", {
    type: "button", textContent: `Tout prendre de la version ${n + 1}`, title: v.source, onclick: () => {
      c.page.conflit.morceaux.filter(Array.isArray).forEach((m, i) => {
        const k = m.findIndex((variante) => variante.versions.includes(n));
        fusion.choix[i] = k;
        document.querySelectorAll(`[name="conflit-${i}"]`)[k].checked = true;
      });
      majChoix();
      valider.focus();
    },
  })));
  valider.disabled = faits < total;
  valider.textContent = faits < total ? `${faits} choix sur ${total}` : "Enregistrer cette page";
  valider.onclick = async () => {
    valider.disabled = true;
    await deciderNumero(() => api("PATCH", `livres/${livreOuvert}/pages`,
      { action: "trancher", page: c.page.id, signature: fusion.signature, choix: fusion.choix }));
  };
}

/* Le livre a changé : on garde les choix en cours, ou on passe au conflit suivant. */
function actualiserFusion() {
  const tous = aTrancher();
  const c = tous.find((x) => x.cle === fusion.cle);
  if (c) return montrerConflit(c);
  if (!tous.length) return $("fusion").close();
  montrerConflit(tous.find((x) => x.cle > fusion.cle) || tous[0]);
}

function passerConflit() {
  const tous = aTrancher();
  const i = tous.findIndex((x) => x.cle === fusion.cle);
  montrerConflit(tous[(i + 1) % tous.length]);
}

/* ----------------------------------------------------------- confirmation */

function confirmer(titre, texte, bouton, action) {
  $("confirmation-titre").textContent = titre;
  $("confirmation-texte").textContent = texte;
  $("confirmation-oui").textContent = bouton;
  $("confirmation-oui").onclick = () => { $("confirmation").close(); agir(action); };
  $("confirmation").showModal();
}

/* -------------------------------------------------------------- commandes */

$("aller-espace").onclick = () => ouvrir(null);
$("message-fermer").onclick = () => signaler("");
$("confirmation-non").onclick = () => $("confirmation").close();
$("theme").onclick = () => {
  localStorage.setItem("theme", document.documentElement.dataset.theme === "sombre" ? "clair" : "sombre");
  appliquerTheme();
  if (etat) afficherEtagere();
};

/* ------------------------------------------------------------ mise à jour */

let installation = false;

$("chercher-maj").onclick = async () => {
  $("maj-texte").textContent = "Recherche en cours…";
  $("maj-notes").textContent = "";
  $("maj-installer").hidden = true;
  $("maj").showModal();
  try {
    const { version, nouvelle } = await api("POST", "mise-a-jour/chercher", {});
    $("maj-texte").textContent = nouvelle
      ? `La version ${nouvelle.version} est disponible. Vous avez la version ${version}. Vos livres sont conservés.`
      : `Vous avez la dernière version (version ${version}).`;
    $("maj-notes").textContent = nouvelle?.notes || "";
    $("maj-installer").hidden = !nouvelle;
    $("maj-installer").dataset.version = nouvelle?.version ?? "";
  } catch (e) {
    $("maj-texte").textContent = e.message;
  }
};
$("maj-fermer").onclick = () => $("maj").close();
$("maj").oncancel = (e) => { if (installation) e.preventDefault(); };
$("maj-installer").onclick = async () => {
  installation = true;
  $("maj-installer").disabled = $("maj-fermer").disabled = true;
  $("maj-texte").textContent = "Téléchargement en cours…";
  try {
    await api("POST", "mise-a-jour/installer", {});
    $("maj-texte").textContent = "Installation en cours. Le logiciel se ferme et se rouvre seul, laissez cette fenêtre ouverte.";
    await attendreVersion(Number($("maj-installer").dataset.version));
  } catch (e) {
    $("maj-texte").textContent = e.message;
  }
  installation = false;
  $("maj-installer").disabled = $("maj-fermer").disabled = false;
};

/* Le logiciel s'arrête, puis répond de nouveau : avec la nouvelle version, ou l'ancienne en cas d'échec. */
async function attendreVersion(voulue) {
  let arrete = false;
  for (let i = 0; i < 600; i++) {
    await new Promise((suite) => setTimeout(suite, 1000));
    try {
      const { version } = await (await fetch("/api/presence")).json();
      if (version === voulue) return location.reload();
      if (arrete) throw new Error("La mise à jour n'a pas abouti. Votre version précédente est remise en place, vos livres sont intacts.");
    } catch (e) {
      if (!(e instanceof TypeError)) throw e;
      arrete = true;
    }
  }
  throw new Error("L'installation est trop longue. Fermez cette fenêtre, puis relancez le logiciel.");
}

systemeSombre.addEventListener("change", () => { if (etat) afficherEtagere(); });

$("nouveau-livre").onclick = () => agir(() => creerLivre([]));
$("creer-avec").onclick = () => agir(async () => {
  // Dans l'ordre affiché : c'est celui des pages sans numéro.
  const videos = etat.videos.filter((v) => cochees.has(v.id)).map((v) => v.id);
  await creerLivre(videos);
});
$("supprimer-livre").onclick = () => supprimerLivre(livreOuvert);
const supprimerLivre = (id) => confirmer(
  "Supprimer ce livre ?",
  "Ses fichiers et leur texte retournent dans « Mon espace ». Les documents Word déjà créés restent.",
  "Supprimer le livre", () => api("DELETE", `livres/${id}`),
);

for (const champ of ["titre", "langue"]) {
  $(champ).onchange = () => {
    document_ = null;
    agir(() => api("PATCH", `livres/${livreOuvert}`, { [champ]: $(champ).value }));
  };
}
$("titre").onkeydown = (e) => { if (e.key === "Enter") $("titre").blur(); };

$("parcourir").onclick = () => $("fichiers").click();
$("fichiers").onchange = () => { ajouter($("fichiers").files); $("fichiers").value = ""; };

const porteFichiers = (e) => e.dataTransfer?.types.includes("Files");
let survols = 0;
addEventListener("dragenter", (e) => { if (porteFichiers(e)) { survols++; document.body.classList.add("survol"); } });
addEventListener("dragleave", (e) => {
  if (porteFichiers(e) && --survols <= 0) { survols = 0; document.body.classList.remove("survol"); }
});
addEventListener("dragover", (e) => { if (porteFichiers(e)) e.preventDefault(); });
addEventListener("drop", (e) => {
  if (!porteFichiers(e)) return;
  e.preventDefault();
  survols = 0;
  document.body.classList.remove("survol");
  if (!document.querySelector("dialog[open]")) ajouter(e.dataTransfer.files);
});
$("fichier-reprise").onchange = () => {
  ajouter($("fichier-reprise").files, aReprendre);
  $("fichier-reprise").value = "";
  if ($("lecteur").open) fermerLecteur();
};
$("lecteur-reprendre").onclick = () => demanderReprise(pageLue);
$("lecteur-accepter").onclick = () => marquer("accepter", [pageLue]);
$("lecteur-valider").onclick = async () => {
  if (!await enregistrerPage()) return;
  const p = pageCourante();
  if (await marquer(p.validee ? "devalider" : "valider", [p.id])) {
    $("lecteur-etat").textContent = p.validee ? "Page à vérifier de nouveau" : p.conflit ? "Page validée, il reste ses conflits à résoudre" : "Page validée";
  }
};
$("lecteur-supprimer").onclick = async () => {
  if (!await enregistrerPage()) return; // une page récupérée garde ses corrections
  const p = pageCourante(), i = rangLecture(p);
  // On passe d'abord à la page suivante, ou à la précédente en fin de livre : le lecteur se
  // fermerait si la page affichée disparaissait.
  const id = ordreLecture[i + 1] ?? ordreLecture[i - 1];
  if (id) ouvrirPage(id);
  else $("lecteur").close();
  if (!await supprimerPage(p)) return id && ouvrirPage(p.id);
  ordreLecture = ordreLecture.filter((autre) => autre !== p.id);
  if (!id) return;
  completerLecteur(pageCourante());
  $("lecteur-etat").textContent = `${nomPage(p)} supprimée. Vous pouvez la récupérer en bas de la liste.`;
};
$("ouvrir-dictionnaire").onclick = $("lecteur-dictionnaire").onclick = () => $("dictionnaire").showModal();
$("dictionnaire-fermer").onclick = () => $("dictionnaire").close();
$("lecteur-contenu").oninput = surligner;
$("lecteur-contenu").onscroll = () => { $("surlignage").scrollTop = $("lecteur-contenu").scrollTop; };
document.addEventListener("selectionchange", () => {
  if ($("lecteur").open && document.activeElement === $("lecteur-contenu")) $("douteux-juste").disabled = !motSelectionne();
});
$("douteux-suivant").onclick = allerAuSuivant;
$("douteux-juste").onclick = motJuste;
$("versions-comparer").onclick = async () => {
  const p = pageCourante();
  if (!p.conflit) return modifierPage("comparer", p.id);
  await fermerLecteur();
  if (!$("lecteur").open) ouvrirFusion(p.id);
};
$("fusion-fermer").onclick = () => $("fusion").close();
$("fusion-passer").onclick = passerConflit;

addEventListener("beforeunload", (e) => { if (envois.length) e.preventDefault(); });

$("tout-cocher").onclick = () => choisirPages(livre.pages.map((p) => p.id), true);
$("tout-decocher").onclick = () => choisirPages(livre.pages.map((p) => p.id), false);
$("choix").onsubmit = (e) => {
  e.preventDefault();
  const demandee = lireIntervalle($("intervalle").value);
  if (!demandee) return signaler("Écrivez les pages voulues ainsi : 12-40, 55");
  const oui = livre.pages.filter((p) => p.numero && demandee(p.numero)).map((p) => p.id);
  if (!oui.length) return signaler("Aucune page de ce livre ne porte ces numéros.");
  const non = livre.pages.map((p) => p.id).filter((id) => !oui.includes(id));
  choisirPages(non, false).then(() => choisirPages(oui, true));
};

$("creer-word").onclick = () => {
  const reste = [
    aTrancher().length ? `${pluriel(aTrancher().length, "page")} en conflit` : "",
    pagesGenees().length ? `${pluriel(pagesGenees().length, "page")} difficile${pagesGenees().length > 1 ? "s" : ""} à lire` : "",
    livre.sans_texte.length ? `${pluriel(livre.sans_texte.length, "image")} sans texte lu` : "",
  ].filter(Boolean).join(", ");
  if (!reste) return creerWord();
  confirmer("Créer le document maintenant ?",
    `Il reste : ${reste}. Le document contiendra ce qui a pu être lu, avec la version que le logiciel juge la meilleure.`,
    "Créer quand même", creerWord);
};
const creerWord = () => agir(async () => {
  const id = livreOuvert;
  $("creer-word").dataset.occupe = "1";
  document_ = null;
  afficherPages();
  try {
    const recu = await api("POST", `livres/${id}/word`, {});
    if (id === livreOuvert) document_ = recu;
  } finally {
    $("creer-word").dataset.occupe = "";
    afficherPages();
  }
});
$("ouvrir-document").onclick = () => agir(() => api("POST", "ouvrir", { fichier: document_.fichier }));
$("montrer-document").onclick = () => agir(() => api("POST", "ouvrir", { fichier: document_.fichier, dossier: true }));

$("page-precedente").onclick = () => changerPage(-1);
$("page-suivante").onclick = () => changerPage(1);
$("reunir").onclick = () => modifierPage("reunir", pageLue);
$("lecteur-fermer").onclick = fermerLecteur;
$("lecteur").oncancel = (e) => { e.preventDefault(); fermerLecteur(); };
$("lecteur-contenu").onchange = enregistrerPage;
$("lecteur-numero").onchange = enregistrerPage;
$("lecteur-incluse").onchange = () => choisirPages([pageLue], $("lecteur-incluse").checked);
