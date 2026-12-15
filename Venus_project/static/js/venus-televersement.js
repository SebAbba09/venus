// Upload page: drag-and-drop on the drop zone, preview of the chosen file
// (name, size), removal before sending.  The server checks the file again.
(function () {
  "use strict";

  var zone = document.querySelector("[data-depot]");
  if (!zone) return;
  var champ = zone.querySelector('input[type="file"]');
  var apercu = document.querySelector("[data-depot-apercu]");
  var nom = apercu.querySelector("[data-depot-nom]");
  var taille = apercu.querySelector("[data-depot-taille]");
  var retirer = apercu.querySelector("[data-depot-retirer]");
  var erreur = document.querySelector("[data-depot-erreur]");
  var MAX = 10 * 1024 * 1024;
  var EXTENSIONS = [".pdf", ".docx", ".txt"];

  function lisible(octets) {
    if (octets < 1024 * 1024) return Math.max(1, Math.round(octets / 1024)) + " Ko";
    return (octets / (1024 * 1024)).toFixed(1).replace(".", ",") + " Mo";
  }

  function afficher() {
    var fichier = champ.files && champ.files[0];
    erreur.textContent = "";
    if (!fichier) {
      apercu.hidden = true;
      zone.classList.remove("vm-dropzone--rempli");
      return;
    }
    var extension = fichier.name.slice(fichier.name.lastIndexOf(".")).toLowerCase();
    if (EXTENSIONS.indexOf(extension) === -1) {
      erreur.textContent = "Format non supporté : choisissez un fichier PDF, DOCX ou TXT.";
    } else if (fichier.size > MAX) {
      erreur.textContent = "Le fichier dépasse 10 Mio.";
    }
    nom.textContent = fichier.name;
    var badge = apercu.querySelector("[data-depot-badge]");
    if (badge) {
      var type = extension.replace(".", "").toUpperCase() || "DOC";
      badge.textContent = type;
      badge.className = "vm-file-badge vm-file-badge--" + type.toLowerCase();
    }
    taille.textContent = lisible(fichier.size);
    apercu.hidden = false;
    zone.classList.add("vm-dropzone--rempli");
  }

  ["dragenter", "dragover"].forEach(function (type) {
    zone.addEventListener(type, function (evenement) {
      evenement.preventDefault();
      zone.classList.add("vm-dropzone--survol");
    });
  });
  ["dragleave", "drop"].forEach(function (type) {
    zone.addEventListener(type, function () {
      zone.classList.remove("vm-dropzone--survol");
    });
  });
  zone.addEventListener("drop", function (evenement) {
    evenement.preventDefault();
    var fichiers = evenement.dataTransfer && evenement.dataTransfer.files;
    if (!fichiers || !fichiers.length) return;
    var transfert = new DataTransfer();
    transfert.items.add(fichiers[0]);
    champ.files = transfert.files;
    afficher();
  });
  champ.addEventListener("change", afficher);
  retirer.addEventListener("click", function () {
    champ.value = "";
    afficher();
    champ.focus();
  });
  afficher();
})();
