// Chargé avant l'affichage : évite un éclair blanc en thème sombre.
const systemeSombre = matchMedia("(prefers-color-scheme: dark)");

function appliquerTheme() {
  document.documentElement.dataset.theme =
    localStorage.getItem("theme") || (systemeSombre.matches ? "sombre" : "clair");
}

systemeSombre.addEventListener("change", appliquerTheme);
appliquerTheme();
