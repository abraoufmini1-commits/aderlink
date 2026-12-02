// Page de présentation publique : prix (formules), essai gratuit et contact WhatsApp viennent des réglages d'ADER LINK.
(function () {
  "use strict";
  var CHECK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><path d="M5 12l5 5L20 7"/></svg>';
  var CROSS = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><path d="M6 6l12 12M18 6L6 18"/></svg>';
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function money(n) { return String(Math.round(n || 0)).replace(/\B(?=(\d{3})+(?!\d))/g, " "); }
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
      document.querySelector(".js-trial-line").textContent = "Essayez gratuitement pendant " + trial + " jours";
      document.querySelector(".js-final-line").textContent = "Commencez vos " + trial + " jours d'essai gratuit aujourd'hui. Nous vous aidons à brancher votre premier routeur.";
    }
    var labels = d.labels || {}, keys = Object.keys(labels);
    var plans = (d.plans || []).filter(function (p) { return p.price > 0; });
    var box = document.getElementById("plans");
    if (!plans.length) { box.innerHTML = "<p class='loading'>Contactez-nous pour connaître nos prix.</p>"; return; }
    box.innerHTML = plans.map(function (p) {
      var routers = p.routers > 0 ? (p.routers === 1 ? "1 routeur" : "Jusqu'à " + p.routers + " routeurs") : "Routeurs sans limite";
      var feats = ["<li>" + CHECK + "<span>Tickets, ventes et rapports</span></li>", "<li>" + CHECK + "<span>Alertes Telegram</span></li>"];
      keys.forEach(function (k) {
        var on = p.features.indexOf(k) >= 0, txt = labels[k];
        if (k === "roaming" && on) txt += p.roaming_routers < 0 ? " (sans limite)" : p.roaming_routers > 0 ? " (" + p.roaming_routers + " routeurs)" : "";
        feats.push("<li class='" + (on ? "" : "no") + "'>" + (on ? CHECK : CROSS) + "<span>" + esc(txt) + "</span></li>");
      });
      var msg = "Bonjour, je suis intéressé par la formule " + p.name + " d'ADER LINK (" + money(p.price) + " F par mois).";
      return "<div class='plan reveal in" + (p.highlight ? " hl" : "") + "'>" + (p.highlight ? "<span class='badge'>Le plus choisi</span>" : "") +
        "<h3>" + esc(p.name) + "</h3><div class='price'>" + money(p.price) + " F <small>/ mois</small></div>" +
        "<div class='routers'>" + routers + "</div><ul>" + feats.join("") + "</ul>" +
        "<a class='btn " + (p.highlight ? "btn-orange" : "btn-line") + " js-wa' target='_blank' rel='noopener' data-msg='" + esc(msg) + "' href='#'>Choisir " + esc(p.name) + "</a></div>";
    }).join("");
    var ex = [], disc = b.discounts || {};
    ["3", "6", "12"].forEach(function (m) { if (+disc[m] > 0) ex.push("<span>" + CHECK + m + " mois : <b>−" + disc[m] + " %</b></span>"); });
    if (+b.extra_router_price > 0) ex.push("<span>Routeur en plus : <b>" + money(b.extra_router_price) + " F / mois</b></span>");
    document.getElementById("extras").innerHTML = ex.join("");
    setContact(d.contact || {});  // les nouveaux boutons « Choisir » aussi
  }

  fetch("/api/vitrine", { credentials: "omit" }).then(function (r) { return r.json(); }).then(render).catch(function () {
    setContact({});
    document.getElementById("plans").innerHTML = "<p class='loading'>Contactez-nous pour connaître nos prix.</p>";
  });
})();
