// Eye button to show or hide a password while it is typed (login and sign-up).
(function () {
  "use strict";

  var OEIL =
    '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" focusable="false">' +
    '<path d="M1.5 12S5.5 4.5 12 4.5 22.5 12 22.5 12 18.5 19.5 12 19.5 1.5 12 1.5 12Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>' +
    '<circle cx="12" cy="12" r="3.2" fill="none" stroke="currentColor" stroke-width="1.8"/></svg>';
  var OEIL_BARRE =
    '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" focusable="false">' +
    '<path d="M1.5 12S5.5 4.5 12 4.5 22.5 12 22.5 12 18.5 19.5 12 19.5 1.5 12 1.5 12Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>' +
    '<circle cx="12" cy="12" r="3.2" fill="none" stroke="currentColor" stroke-width="1.8"/>' +
    '<path d="M3.5 3.5 20.5 20.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>';

  function ajouterBouton(champ) {
    var conteneur = champ.parentNode;
    conteneur.classList.add("vm-auth-control--password");
    var bouton = document.createElement("button");
    bouton.type = "button";
    bouton.className = "vm-auth-password-toggle";
    bouton.setAttribute("aria-controls", champ.id);

    function afficher(visible) {
      champ.type = visible ? "text" : "password";
      bouton.innerHTML = visible ? OEIL_BARRE : OEIL;
      bouton.setAttribute("aria-pressed", visible ? "true" : "false");
      bouton.setAttribute("aria-label", visible ? "Masquer le mot de passe" : "Afficher le mot de passe");
      bouton.title = bouton.getAttribute("aria-label");
    }

    bouton.addEventListener("click", function () {
      afficher(champ.type === "password");
      champ.focus();
    });
    // Never submit a password field left visible as plain text.
    if (champ.form) {
      champ.form.addEventListener("submit", function () { afficher(false); });
    }
    afficher(false);
    conteneur.appendChild(bouton);
  }

  document.querySelectorAll('.vm-auth-control input[type="password"]').forEach(ajouterBouton);
})();
