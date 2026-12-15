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
    // Ctrl K (⌘ K on a Mac): search the conversations.
    if ((evenement.ctrlKey || evenement.metaKey) && !evenement.altKey && !evenement.shiftKey
        && evenement.key.toLowerCase() === "k") {
      var recherche = document.querySelector("[data-vm-recherche]");
      if (recherche) {
        evenement.preventDefault();
        window.location.href = recherche.href;
      }
      return;
    }
    if (evenement.key === "Escape" && bouton.getAttribute("aria-expanded") === "true") {
      ouvrir(false);
      bouton.focus();
    }
  });
  window.matchMedia("(min-width: 700px)").addEventListener("change", function (requete) {
    if (requete.matches) ouvrir(false);
  });

  // Header (15/12/2026): "condensed" once the page is scrolled, hidden while
  // going down on narrow screens and back when going up; its visible height
  // is published as --vm-entete-h for the elements that stick under it.
  var racineDoc = document.documentElement;
  var etroit = window.matchMedia("(max-width: 699px)");
  var bande = document.querySelector(".vm-app-band");
  var dernierY = window.scrollY;
  var condense = false;
  var cache = false;
  var enAttente = false;

  function hauteurEntete() {
    var h = 0;
    if (etroit.matches) {
      h = cache ? 0 : menu.offsetHeight;
    } else if (bande) {
      h = bande.offsetHeight;
    }
    racineDoc.style.setProperty("--vm-entete-h", h + "px");
  }

  function surDefilement() {
    enAttente = false;
    var y = Math.max(window.scrollY, 0);
    // Hysteresis, so that the shrinking header never makes the page jump back.
    if (!condense && y > 48) condense = true;
    else if (condense && y < 4) condense = false;
    racineDoc.classList.toggle("vm-condense", condense);

    var menuOuvert = bouton.getAttribute("aria-expanded") === "true";
    var dansEntete = menu.contains(document.activeElement) && document.activeElement !== document.body;
    if (!etroit.matches || menuOuvert || y < 80) {
      cache = false;
    } else if (y > dernierY + 6 && !dansEntete) {
      cache = true;
    } else if (y < dernierY - 6) {
      cache = false;
    }
    racineDoc.classList.toggle("vm-entete-cache", cache);
    dernierY = y;
    hauteurEntete();
  }

  window.addEventListener("scroll", function () {
    if (!enAttente) {
      enAttente = true;
      window.requestAnimationFrame(surDefilement);
    }
  }, { passive: true });
  etroit.addEventListener("change", surDefilement);
  if (window.ResizeObserver) {
    var observateur = new ResizeObserver(hauteurEntete);
    observateur.observe(menu);
    if (bande) observateur.observe(bande);
  }
  surDefilement();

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
