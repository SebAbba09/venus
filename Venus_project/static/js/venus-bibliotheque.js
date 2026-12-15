// Library gallery: filter by title and status without reloading, and move
// between the tiles with the arrow keys (like a grid of game cartridges).
(function () {
  "use strict";

  var galerie = document.querySelector("[data-galerie]");
  if (!galerie) return;
  var tuiles = Array.prototype.slice.call(galerie.querySelectorAll(".vm-tile"));
  var recherche = document.querySelector("[data-galerie-recherche]");
  var puces = Array.prototype.slice.call(document.querySelectorAll("[data-galerie-statut]"));
  var vide = document.querySelector("[data-galerie-vide]");
  var statut = "";

  function filtrer() {
    var texte = (recherche && recherche.value || "").trim().toLowerCase();
    var visibles = 0;
    tuiles.forEach(function (tuile) {
      var ok = (!statut || tuile.dataset.statut === statut) &&
        (!texte || tuile.dataset.titre.indexOf(texte) !== -1);
      tuile.hidden = !ok;
      if (ok) visibles += 1;
    });
    if (vide) vide.hidden = visibles !== 0;
  }

  puces.forEach(function (puce) {
    puce.addEventListener("click", function () {
      statut = puce.dataset.galerieStatut;
      puces.forEach(function (autre) { autre.setAttribute("aria-pressed", autre === puce ? "true" : "false"); });
      filtrer();
    });
  });
  if (recherche) recherche.addEventListener("input", filtrer);

  // Arrow keys: move the focus to the neighbouring visible tile.
  galerie.addEventListener("keydown", function (evenement) {
    var touches = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: "bas", ArrowUp: "haut" };
    if (!(evenement.key in touches) || !evenement.target.classList.contains("vm-tile-focus")) return;
    var visibles = tuiles.filter(function (t) { return !t.hidden; });
    var actuelle = evenement.target.closest(".vm-tile");
    var index = visibles.indexOf(actuelle);
    if (index === -1) return;
    var colonnes = Math.max(1, Math.round(galerie.clientWidth / actuelle.offsetWidth));
    var pas = touches[evenement.key];
    var cible = index + (pas === "bas" ? colonnes : pas === "haut" ? -colonnes : pas);
    if (cible < 0 || cible >= visibles.length) return;
    evenement.preventDefault();
    visibles[cible].querySelector(".vm-tile-focus").focus();
  });

  // Close an open action menu when another one opens or on outside click.
  document.addEventListener("click", function (evenement) {
    document.querySelectorAll(".vm-menu[open]").forEach(function (menu) {
      if (!menu.contains(evenement.target)) menu.removeAttribute("open");
    });
  });
})();
