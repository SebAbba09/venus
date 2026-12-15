// Loaded in <head>, before the page is drawn: apply the saved theme at once
// so a dark page never flashes white (see venus-commun.js for the switch).
(function () {
  try {
    var theme = localStorage.getItem("vm-theme");
    if (theme === "sombre") document.documentElement.setAttribute("data-theme", "dark");
    if (theme === "clair") document.documentElement.setAttribute("data-theme", "light");
    var replie = localStorage.getItem("vm-volet-replie");
    if (replie === "1") document.documentElement.setAttribute("data-volet", "replie");
  } catch (e) { /* storage blocked: automatic theme */ }
})();
