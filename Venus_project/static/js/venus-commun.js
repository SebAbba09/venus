// Shared page behaviours, without inline JavaScript (the Content-Security-Policy
// forbids onclick=/onchange= attributes):
//  - data-confirm-message on a submit button or a form: ask before sending;
//  - data-auto-submit on a select: send its form when the choice changes;
//  - [data-theme-cycle]: automatic / light / dark theme, kept in this browser.
(function () {
  "use strict";

  document.addEventListener("submit", function (evenement) {
    var bouton = evenement.submitter;
    var message = (bouton && bouton.dataset.confirmMessage) || evenement.target.dataset.confirmMessage;
    if (message && !window.confirm(message)) {
      evenement.preventDefault();
    }
  });

  document.addEventListener("change", function (evenement) {
    var champ = evenement.target;
    if (champ.matches && champ.matches("select[data-auto-submit]") && champ.form) {
      champ.form.requestSubmit();
    }
  });

  var THEMES = ["auto", "clair", "sombre"];
  function appliquer(theme) {
    var racine = document.documentElement;
    if (theme === "clair") racine.setAttribute("data-theme", "light");
    else if (theme === "sombre") racine.setAttribute("data-theme", "dark");
    else racine.removeAttribute("data-theme");
    racine.setAttribute("data-theme-choix", theme);
    var libelle = {auto: "automatique", clair: "clair", sombre: "sombre"}[theme];
    document.querySelectorAll("[data-theme-cycle]").forEach(function (bouton) {
      bouton.setAttribute("aria-label", "Thème : " + libelle + " (changer)");
      bouton.setAttribute("title", "Thème : " + libelle);
    });
  }
  var actuel = "auto";
  try { actuel = localStorage.getItem("vm-theme") || "auto"; } catch (e) { /* storage blocked */ }
  if (THEMES.indexOf(actuel) === -1) actuel = "auto";
  appliquer(actuel);
  // One discreet button: automatic -> light -> dark -> automatic.
  document.addEventListener("click", function (evenement) {
    var bouton = evenement.target.closest && evenement.target.closest("[data-theme-cycle]");
    if (!bouton) return;
    actuel = THEMES[(THEMES.indexOf(actuel) + 1) % THEMES.length];
    try { localStorage.setItem("vm-theme", actuel); } catch (e) { /* storage blocked */ }
    appliquer(actuel);
  });
})();
