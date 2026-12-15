// Phone format of the menu: the button of the top bar opens the side menu as
// a drawer; Escape, the veil or a link closes it (static/css « Menu adaptatif »).
(function () {
  "use strict";

  var menu = document.getElementById("vm-side");
  if (!menu) return;
  var bouton = menu.querySelector(".vm-side-toggle");
  var voile = document.querySelector("[data-vm-side-voile]");
  if (!bouton) return;

  function ouvrir(ouvert) {
    menu.classList.toggle("vm-side--ouvert", ouvert);
    bouton.setAttribute("aria-expanded", ouvert ? "true" : "false");
    bouton.setAttribute("aria-label", ouvert ? "Fermer le menu" : "Ouvrir le menu");
    if (voile) voile.hidden = !ouvert;
    document.body.classList.toggle("vm-menu-ouvert", ouvert);
    if (ouvert) {
      var premier = menu.querySelector(".vm-side-panneau a, .vm-side-panneau button");
      if (premier) premier.focus();
    }
  }

  bouton.addEventListener("click", function () {
    ouvrir(bouton.getAttribute("aria-expanded") !== "true");
  });
  if (voile) voile.addEventListener("click", function () { ouvrir(false); });
  document.addEventListener("keydown", function (evenement) {
    if (evenement.key === "Escape" && bouton.getAttribute("aria-expanded") === "true") {
      ouvrir(false);
      bouton.focus();
    }
  });
  window.matchMedia("(min-width: 700px)").addEventListener("change", function (requete) {
    if (requete.matches) ouvrir(false);
  });

  // Wide screens: fold the panel into an icon rail, remembered in this browser.
  var replier = menu.querySelector("[data-vm-replier]");
  function etatReplie(replie) {
    var racine = document.documentElement;
    if (replie) racine.setAttribute("data-volet", "replie");
    else racine.removeAttribute("data-volet");
    if (replier) {
      replier.setAttribute("aria-label", replie ? "Déplier le volet" : "Replier le volet");
      replier.setAttribute("title", replie ? "Déplier le volet" : "Replier le volet");
      replier.setAttribute("aria-expanded", replie ? "false" : "true");
    }
    try { localStorage.setItem("vm-volet-replie", replie ? "1" : "0"); } catch (e) { /* storage blocked */ }
  }
  if (replier) {
    etatReplie(document.documentElement.getAttribute("data-volet") === "replie");
    replier.addEventListener("click", function () {
      etatReplie(document.documentElement.getAttribute("data-volet") !== "replie");
    });
  }
})();
