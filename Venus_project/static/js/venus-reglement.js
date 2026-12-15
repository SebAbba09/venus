/* Règlement intérieur (15/12/2026): reading progress, contents that follows
 * the reading, search inside the text, back to top.
 * Without JavaScript the page stays a plain, fully readable text. */
(function () {
  "use strict";

  var regl = document.querySelector("[data-regl]");
  if (!regl) {
    return;
  }
  var texte = regl.querySelector(".vm-regl-texte");
  var sommaire = regl.querySelector("[data-regl-sommaire]");
  var articles = Array.prototype.slice.call(regl.querySelectorAll("[data-regl-article]"));
  var sections = Array.prototype.slice.call(regl.querySelectorAll("[data-regl-section]"));
  var barre = document.querySelector("[data-regl-progression]");
  var haut = document.querySelector("[data-regl-haut]");
  regl.classList.add("vm-regl--js");

  // Two columns when there is room (the side menu may be open or folded).
  function largeur() {
    var large = regl.clientWidth >= 860;
    var avant = regl.classList.contains("vm-regl--large");
    regl.classList.toggle("vm-regl--large", large);
    if (sommaire && large !== avant) {
      sommaire.open = large;
    }
  }
  if (sommaire) {
    sommaire.open = false;
  }
  largeur();
  if (window.ResizeObserver) {
    new ResizeObserver(largeur).observe(regl);
  } else {
    window.addEventListener("resize", largeur);
  }

  // Narrow screens: the contents closes once a title is chosen.
  if (sommaire) {
    sommaire.addEventListener("click", function (e) {
      if (e.target.closest("a") && !regl.classList.contains("vm-regl--large")) {
        sommaire.open = false;
      }
    });
  }

  // Reading progress and back-to-top button.
  var attente = false;
  function defilement() {
    attente = false;
    var boite = texte.getBoundingClientRect();
    var parcours = boite.height - window.innerHeight;
    var part = parcours > 0 ? Math.min(Math.max(-boite.top / parcours, 0), 1) : 1;
    if (barre) {
      barre.style.transform = "scaleX(" + part.toFixed(4) + ")";
    }
    if (haut) {
      haut.hidden = window.scrollY < 600;
    }
  }
  window.addEventListener("scroll", function () {
    if (!attente) {
      attente = true;
      window.requestAnimationFrame(defilement);
    }
  }, { passive: true });
  defilement();
  if (haut) {
    haut.addEventListener("click", function () {
      var doux = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      window.scrollTo({ top: 0, behavior: doux ? "smooth" : "auto" });
      var champ = regl.querySelector("[data-regl-recherche]");
      if (champ) {
        champ.focus({ preventScroll: true });
      }
    });
  }

  // The contents follows the article being read.
  function marquer(id) {
    regl.querySelectorAll(".vm-regl-actif").forEach(function (el) {
      el.classList.remove("vm-regl-actif");
    });
    regl.querySelectorAll(".vm-regl-ouvert").forEach(function (el) {
      el.classList.remove("vm-regl-ouvert");
    });
    var lien = regl.querySelector('[data-regl-lien-article="' + id + '"]');
    if (lien) {
      lien.classList.add("vm-regl-actif");
      var titre = lien.closest("[data-regl-lien-section]");
      if (titre) {
        titre.classList.add("vm-regl-ouvert");
      }
      if (regl.classList.contains("vm-regl--large") && lien.scrollIntoView) {
        var liste = regl.querySelector(".vm-regl-nav-colle");
        var b = lien.getBoundingClientRect();
        var c = liste.getBoundingClientRect();
        if (b.top < c.top || b.bottom > c.bottom) {
          liste.scrollTop += b.top - c.top - c.height / 3;
        }
      }
    }
  }
  if (window.IntersectionObserver && articles.length) {
    var visibles = {};
    var observateur = new IntersectionObserver(function (entrees) {
      entrees.forEach(function (entree) {
        visibles[entree.target.id] = entree.isIntersecting;
      });
      for (var i = 0; i < articles.length; i += 1) {
        if (visibles[articles[i].id] && !articles[i].hidden) {
          marquer(articles[i].id);
          return;
        }
      }
    }, { rootMargin: "-15% 0px -65% 0px" });
    articles.forEach(function (a) { observateur.observe(a); });
    marquer(articles[0].id);
  }

  // Search inside the text (accents and capitals ignored).
  var champ = regl.querySelector("[data-regl-recherche]");
  var compte = regl.querySelector("[data-regl-compte]");
  var vide = regl.querySelector("[data-regl-vide]");
  function normaliser(s) {
    return s.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
  }
  var contenus = articles.map(function (a) { return normaliser(a.textContent); });

  // Highlight the word found (accents ignored; a text node whose normalised
  // form changes length is left as it is).
  function surligner(mot) {
    regl.querySelectorAll("mark.vm-regl-trouve").forEach(function (m) {
      var parent = m.parentNode;
      m.replaceWith(document.createTextNode(m.textContent));
      parent.normalize();
    });
    if (!mot) {
      return;
    }
    articles.forEach(function (a) {
      if (a.hidden) {
        return;
      }
      var parcours = document.createTreeWalker(a, NodeFilter.SHOW_TEXT);
      var noeuds = [];
      while (parcours.nextNode()) {
        noeuds.push(parcours.currentNode);
      }
      noeuds.forEach(function (n) {
        if (n.parentElement.closest(".vm-regl-ancre, .vm-regl-decisions")) {
          return;
        }
        var brut = n.nodeValue;
        var norme = normaliser(brut);
        var i = norme.indexOf(mot);
        if (i === -1 || norme.length !== brut.length) {
          return;
        }
        var morceaux = document.createDocumentFragment();
        var pos = 0;
        while (i !== -1) {
          morceaux.appendChild(document.createTextNode(brut.slice(pos, i)));
          var marque = document.createElement("mark");
          marque.className = "vm-regl-trouve";
          marque.textContent = brut.slice(i, i + mot.length);
          morceaux.appendChild(marque);
          pos = i + mot.length;
          i = norme.indexOf(mot, pos);
        }
        morceaux.appendChild(document.createTextNode(brut.slice(pos)));
        n.replaceWith(morceaux);
      });
    });
  }

  function chercher() {
    var mot = normaliser(champ.value.trim());
    var trouves = 0;
    articles.forEach(function (a, i) {
      var garde = !mot || contenus[i].indexOf(mot) !== -1;
      a.hidden = !garde;
      if (garde) {
        trouves += 1;
      }
      var lien = regl.querySelector('[data-regl-lien-article="' + a.id + '"]');
      if (lien) {
        lien.hidden = !garde;
      }
    });
    sections.forEach(function (s) {
      var reste = s.querySelector("[data-regl-article]:not([hidden])");
      s.hidden = !reste;
      var lien = regl.querySelector('[data-regl-lien-section="' + s.id + '"]');
      if (lien) {
        lien.hidden = !reste;
        lien.classList.toggle("vm-regl-ouvert", Boolean(mot && reste));
      }
    });
    regl.classList.toggle("vm-regl--recherche", Boolean(mot));
    if (compte) {
      compte.textContent = mot ? (trouves ? trouves + " article" + (trouves > 1 ? "s" : "") + " trouvé" + (trouves > 1 ? "s" : "") : "") : "";
    }
    if (vide) {
      vide.hidden = !mot || trouves > 0;
    }
    surligner(mot);
    if (mot) {
      // Back to the first result when the reader was further down.
      var debut = regl.getBoundingClientRect().top + window.scrollY - 70;
      if (window.scrollY > debut) {
        window.scrollTo({ top: Math.max(debut, 0) });
      }
    }
    defilement();
  }
  if (champ) {
    var minuterie = null;
    champ.addEventListener("input", function () {
      window.clearTimeout(minuterie);
      minuterie = window.setTimeout(chercher, 120);
    });
    champ.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && champ.value) {
        e.preventDefault();
        champ.value = "";
        chercher();
      }
    });    // The browser may restore the last word typed when coming back to the page.
    window.addEventListener("pageshow", function () {
      if (champ.value.trim()) {
        chercher();
      }
    });
    if (champ.value.trim()) {
      chercher();
    }
  }
})();
