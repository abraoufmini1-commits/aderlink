// Page de présentation publique : prix (formules), essai gratuit et contact WhatsApp viennent des réglages d'ADER LINK.
(function () {
  "use strict";
  var CHECK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><path d="M5 12l5 5L20 7"/></svg>';
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function digits(phone) {
    var d = String(phone || "").replace(/\D/g, "");
    if (d.length === 8) d = "227" + d;  // numéro du Niger sans indicatif
    return d;
  }
  document.getElementById("yr").textContent = new Date().getFullYear();

  // apparition douce au défilement
  var els = document.querySelectorAll(".reveal");
  if ("IntersectionObserver" in window) {
    var io = new IntersectionObserver(function (es) {
      es.forEach(function (e) { if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } });
    }, { rootMargin: "0px 0px -40px 0px" });
    [].forEach.call(els, function (el) { io.observe(el); });
  } else [].forEach.call(els, function (el) { el.classList.add("in"); });

  function setContact(c) {
    var d = digits(c && c.phone);
    [].forEach.call(document.querySelectorAll(".js-wa"), function (a) {
      if (d) a.href = "https://wa.me/" + d + "?text=" + encodeURIComponent(a.dataset.msg || "Bonjour");
      else a.href = "/login";
    });
    if (d) {
      var call = document.querySelector(".js-call");
      call.href = "tel:+" + d;
      call.hidden = false;
      document.querySelector(".float-wa").classList.add("on");
    }
    if (c && c.name) [].forEach.call(document.querySelectorAll(".js-company"), function (s) { s.textContent = c.name; });
  }

  function render(d) {
    setContact(d.contact || {});
    var b = d.billing || {}, trial = +b.trial_days || 0;
    if (trial > 0) {
      [].forEach.call(document.querySelectorAll(".js-trial-btn"), function (s) { s.textContent = "Essai gratuit " + trial + " jours"; });
      document.querySelector(".js-trial-line").textContent = "L'essai est gratuit pendant " + trial + " jours.";
      document.querySelector(".js-final-line").textContent = "Commencez vos " + trial + " jours d'essai gratuit aujourd'hui. Nous vous aidons à brancher votre premier routeur.";
    }
    setContact(d.contact || {});  // les nouveaux boutons « Choisir » aussi
  }

  fetch("/api/vitrine", { credentials: "omit" }).then(function (r) { return r.json(); }).then(render).catch(function () {
    setContact({});
  });
})();
