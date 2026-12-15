/* Code screen (15/12/2026): 6 boxes filling the real field, countdowns.
 * Without JavaScript the page keeps the single 6-digit field. */
(function () {
  "use strict";

  var form = document.querySelector("[data-otp]");
  if (!form) {
    return;
  }
  var source = form.querySelector("input[name='code']");
  var groupe = form.querySelector("[data-otp-cases]");
  var cases = Array.prototype.slice.call(form.querySelectorAll("[data-otp-case]"));
  if (!source || !groupe || cases.length !== 6) {
    return;
  }

  // Boxes replace the single field; the field still carries the value.
  form.querySelector(".vm-otp-source").hidden = true;
  source.removeAttribute("required");
  source.removeAttribute("pattern");
  source.removeAttribute("autofocus");
  groupe.hidden = false;

  function synchroniser() {
    source.value = cases.map(function (c) { return c.value; }).join("");
    groupe.classList.toggle("vm-otp-cases--complet", source.value.length === 6);
  }

  function remplir(depuis, chiffres) {
    var i = depuis;
    chiffres.split("").forEach(function (chiffre) {
      if (i < cases.length) {
        cases[i].value = chiffre;
        i += 1;
      }
    });
    synchroniser();
    var suivante = cases[Math.min(i, cases.length - 1)];
    if (source.value.length === 6) {
      form.querySelector(".vm-otp-valider").focus();
    } else {
      suivante.focus();
    }
  }

  cases.forEach(function (c, index) {
    c.addEventListener("input", function () {
      var chiffres = c.value.replace(/\D/g, "");
      c.value = "";
      groupe.classList.remove("vm-otp-cases--erreur");
      if (chiffres) {
        remplir(index, chiffres); // also handles the code autofilled by phones
      } else {
        synchroniser();
      }
    });
    c.addEventListener("keydown", function (e) {
      if (e.key === "Backspace" && !c.value && index > 0) {
        e.preventDefault();
        cases[index - 1].value = "";
        cases[index - 1].focus();
        synchroniser();
      } else if (e.key === "ArrowLeft" && index > 0) {
        e.preventDefault();
        cases[index - 1].focus();
      } else if (e.key === "ArrowRight" && index < cases.length - 1) {
        e.preventDefault();
        cases[index + 1].focus();
      }
    });
    c.addEventListener("paste", function (e) {
      var texte = (e.clipboardData || window.clipboardData).getData("text") || "";
      var chiffres = texte.replace(/\D/g, "").slice(0, 6);
      if (chiffres) {
        e.preventDefault();
        cases.forEach(function (autre) { autre.value = ""; });
        remplir(0, chiffres);
      }
    });
    c.addEventListener("focus", function () { c.select(); });
  });

  form.addEventListener("submit", function (e) {
    synchroniser();
    if (source.value.length !== 6) {
      e.preventDefault();
      groupe.classList.add("vm-otp-cases--erreur");
      var vide = cases.filter(function (c) { return !c.value; })[0] || cases[0];
      vide.focus();
    }
  });

  // A wrong code: start again from the first box.
  if (!form.hasAttribute("data-otp-erreur") && source.value.length === 6) {
    remplir(0, source.value);
  } else {
    source.value = "";
    cases[0].focus();
  }

  function minutes(s) {
    var m = Math.floor(s / 60);
    var r = s % 60;
    return (m < 10 ? "0" : "") + m + ":" + (r < 10 ? "0" : "") + r;
  }

  // Validity countdown.
  var expire = form.querySelector("[data-otp-expire]");
  var compteur = form.querySelector("[data-otp-compteur]");
  var restant = expire ? parseInt(expire.getAttribute("data-otp-expire"), 10) || 0 : 0;
  // Resend countdown.
  var renvoi = document.querySelector("[data-otp-renvoi]");
  var bouton = renvoi && renvoi.querySelector("[data-otp-renvoi-bouton]");
  var attente = renvoi && renvoi.querySelector("[data-otp-attente]");
  var attenteS = renvoi && renvoi.querySelector("[data-otp-attente-s]");
  var avantRenvoi = renvoi ? parseInt(renvoi.getAttribute("data-otp-renvoi"), 10) || 0 : 0;
  if (bouton && avantRenvoi > 0) {
    bouton.disabled = true;
  }

  var minuterie = window.setInterval(function () {
    if (restant > 0 && compteur) {
      restant -= 1;
      compteur.textContent = minutes(restant);
      if (restant === 0) {
        expire.textContent = "Le code a expiré : demandez-en un nouveau.";
        expire.classList.add("vm-otp-expire--fini");
      } else if (restant <= 60) {
        expire.classList.add("vm-otp-expire--bientot");
      }
    }
    if (avantRenvoi > 0) {
      avantRenvoi -= 1;
      if (attenteS) {
        attenteS.textContent = avantRenvoi;
      }
      if (avantRenvoi === 0) {
        if (bouton) {
          bouton.disabled = false;
        }
        if (attente) {
          attente.hidden = true;
        }
      }
    }
    if (restant === 0 && avantRenvoi === 0) {
      window.clearInterval(minuterie);
    }
  }, 1000);
})();
