/* ADER LINK — page Routeurs */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var nf = new Intl.NumberFormat("fr-FR");
  var ic = window.AderShell.icon;
  var S = { routers: [], demo: false, canWrite: true, quota: null, role: "admin" };
  var COLORS = ["av-blue", "av-orange", "av-navy", "av-teal"];

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function api(path, body) {
    var opt = { credentials: "same-origin", headers: {} };
    if (body !== undefined) {
      opt.method = "POST"; opt.headers["Content-Type"] = "application/json"; opt.headers["X-AderLink"] = "1";
      opt.body = JSON.stringify(body);
    }
    return fetch(path, opt).then(function (r) {
      if (r.status === 401) { location.href = "/login"; throw new Error("Non connecté"); }
      return r.json().catch(function () { throw new Error("Redémarrez ADER LINK (ancienne version en cours)"); })
        .then(function (d) { if (!r.ok) throw new Error(d.error || "Erreur " + r.status); return d; });
    });
  }
  function initials(name) {
    var w = String(name).replace(/^(zone|wifi)\s+/i, "").split(/\s+/).filter(Boolean);
    return ((w[0] || "?")[0] + (w[1] ? w[1][0] : (w[0] || "")[1] || "")).toUpperCase();
  }
  function duration(s) {
    if (s == null) return "–";
    var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    return d ? d + " j " + h + " h" : h ? h + " h " + m + " min" : m + " min";
  }
  function byId(id) { return S.routers.find(function (r) { return r.id === id; }); }

  // --- liste ---------------------------------------------------------------------------
  function load() {
    return AL.swr("/api/routers", api, load).then(function (d) {
      S.routers = d.routers; S.demo = d.demo; S.canWrite = d.can_write; S.quota = d.quota || null; S.role = d.role;
      $("demoBanner").hidden = !d.demo;
      $("addBtn").hidden = !S.canWrite;
      var q = $("quota");
      if (S.quota) {
        var full = S.quota.used >= S.quota.max;
        q.className = "card quota" + (full ? " quota-full" : "");
        q.innerHTML = "<div>Mes routeurs : <strong class='num'>" + nf.format(S.quota.used) + " / " + nf.format(S.quota.max) + "</strong>" +
          "<div class='quota-sub'>" + (full ? "Limite atteinte : contactez votre fournisseur pour ajouter des routeurs." : "Vous pouvez encore en ajouter " + nf.format(S.quota.max - S.quota.used) + ".") + "</div></div>" +
          "<div class='quota-meter'><span data-w='" + Math.min(100, S.quota.max ? S.quota.used / S.quota.max * 100 : 100) + "'></span></div>";
        q.querySelector("[data-w]").style.width = q.querySelector("[data-w]").dataset.w + "%";
        q.hidden = false;
      } else q.hidden = true;
      render();
    });
  }
  function render() {
    var q = $("search").value.trim().toLowerCase();
    var list = S.routers.filter(function (r) { return !q || (r.name + " " + r.ssid + " " + r.location + " " + r.host).toLowerCase().indexOf(q) >= 0; });
    $("list").innerHTML = list.length ? list.map(function (r, i) {
      var st = r.status === "pending" ? "<span class='pill pill-pending'>● À installer</span>"
        : r.status === "online" ? "<span class='pill pill-online'>● En ligne</span>"
        : r.status === "offline" ? "<span class='pill pill-offline'>● Hors ligne</span>" : "<span class='pill pill-unknown'>● En attente</span>";
      var act = function (a, label, icon) { return "<button type='button' class='act' data-act='" + a + "' data-id='" + esc(r.id) + "'>" + ic(icon) + "<span>" + label + "</span></button>"; };
      return "<article class='card router-card'>" +
        "<div class='rc-head'>" + (r.has_logo ? "<span class='avatar avatar-logo'><img alt='' src='/api/routers/" + encodeURIComponent(r.id) + "/logo'></span>"
          : "<span class='avatar " + COLORS[S.routers.indexOf(r) % COLORS.length] + "'>" + esc(initials(r.name)) + "</span>") +
        "<div class='rc-main'><div class='rc-name'>" + esc(r.name) + "</div>" +
        "<div class='rc-meta'>Wi-Fi " + esc(r.ssid) + (r.location ? " · " + esc(r.location) : "") + "</div>" +
        (r.installed ? "<div class='rc-meta'>" + esc(r.board || "Modèle inconnu") + " · " + esc(r.host) + (r.status === "online" ? " · " + nf.format(r.active || 0) + " connectés" : "") + "</div>"
          : "<div class='rc-meta'>Pas encore installé : touchez <strong>Installer</strong></div>") + "</div>" +
        st + "</div>" +
        (r.owner_name ? "<div class='rc-meta rc-owner'>" + ic("user") + " Client : <strong>" + esc(r.owner_name) + "</strong></div>" : "") +
        "<div class='act-grid" + (S.canWrite ? "" : " act-grid-4") + "'>" + act("details", "Détails", "info") + (S.canWrite ? act("edit", "Modifier", "pencil") : "") + act("forfaits", "Profils", "ticket") +
        (S.canWrite ? act("pv", "Points de vente", "store") : "") + act("sessions", "Connectés", "wifi") + (S.canWrite ? act("install", "Installer", "terminal") + act("winbox", r.remote ? "À distance" : "Winbox", "winbox") + act("old", "Anciens tickets", "clock") : "") + "</div></article>";
    }).join("") : "<div class='card empty'>" + (S.routers.length ? "Aucun routeur ne correspond." : "Aucun routeur. Cliquez sur <strong>+ Ajouter</strong> pour enregistrer votre premier MikroTik.") + "</div>";
  }
  $("search").addEventListener("input", render);
  $("list").addEventListener("click", function (e) {
    var b = e.target.closest("[data-act]");
    if (!b) return;
    var r = byId(b.dataset.id);
    ({ details: details, edit: edit, forfaits: forfaits, pv: pointsVente, sessions: sessions, install: install, winbox: winbox, old: oldTickets })[b.dataset.act](r, b);
  });
  $("addBtn").addEventListener("click", function () {
    if (S.quota && S.quota.used >= S.quota.max) {
      sheet("Limite atteinte", "router", "<p class='pane-sub'>Votre abonnement permet <strong>" + nf.format(S.quota.max) + " routeur" + (S.quota.max > 1 ? "s" : "") +
        "</strong> et vous les utilisez tous. Pour en ajouter, contactez votre fournisseur : il peut augmenter votre limite en une minute.</p>");
      return;
    }
    edit(null);
  });

  // --- feuille (bas de l'écran sur téléphone, fenêtre au centre sur ordinateur) -------------------------
  var lastFocus = null;
  function sheet(title, icon, body, foot) {
    lastFocus = document.activeElement;
    $("bsTitle").textContent = title;
    $("bsIco").innerHTML = ic(icon);
    $("bsClose").innerHTML = ic("x");
    $("bsBody").innerHTML = body;
    $("bsBody").onclick = null;
    $("bsFoot").innerHTML = foot || "<button class='btn-prev' type='button' data-close>Fermer</button>";
    $("bs").hidden = false; $("bsShade").classList.add("open");
    document.body.classList.add("no-scroll");
    var f = $("bs").querySelector("input, textarea, .btn, button[data-close]");
    setTimeout(function () { (f || $("bsClose")).focus(); }, 50);
  }
  function close() {
    $("bs").hidden = true; $("bsShade").classList.remove("open");
    document.body.classList.remove("no-scroll");
    if (lastFocus) lastFocus.focus();
  }
  $("bsClose").addEventListener("click", close);
  $("bsShade").addEventListener("click", close);
  $("bs").addEventListener("click", function (e) { if (e.target.closest("[data-close]")) close(); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !$("bs").hidden) close(); });
  function msg(kind, text) {
    var n = $("bsMsg");
    if (!n) return;
    n.className = "notice show notice-" + kind; n.innerHTML = text;
  }

  // --- détails ------------------------------------------------------------------------------------
  function details(r) {
    var row = function (k, v) { return "<div><dt>" + k + "</dt><dd>" + v + "</dd></div>"; };
    sheet("Détails de " + r.name, "info", "<dl class='check-dl'>" +
      row("État", r.status === "online" ? "En ligne" : r.status === "offline" ? "Hors ligne" + (r.error ? " — " + esc(r.error) : "") : "En attente") +
      row("Modèle", esc(r.board || "–")) + row("RouterOS", esc(r.version || "–")) +
      row("Adresse IP", "<span class='mono'>" + esc(r.host) + ":" + r.port + "</span>") +
      row("Interface Internet", esc(r.wan_interface || "–")) + row("Nom du Wi-Fi", esc(r.ssid)) +
      row("Connectés", nf.format(r.active || 0)) + row("Processeur / mémoire", (r.cpu != null ? r.cpu + " %" : "–") + " / " + (r.memory != null ? r.memory + " %" : "–")) +
      row("Allumé depuis", duration(r.uptime_s)) + row("Comptes hotspot", r.tickets != null ? nf.format(r.tickets) : "–") +
      row("Longueur des codes", r.code_length + " chiffres") + row("Points de vente", nf.format(r.points_vente.length)) + "</dl>");
  }

  // --- ajouter / modifier : l'essentiel d'abord, le reste dans « Plus de paramètres » ---------------
  function cropSquare(file) {
    return new Promise(function (ok, ko) {
      if (!/^image\//.test(file.type)) return ko(new Error("Choisissez une image (PNG, JPG, GIF ou SVG)"));
      if (file.size > 8 * 1024 * 1024) return ko(new Error("Image trop lourde (8 Mo au plus)"));
      var img = new Image(), reader = new FileReader();
      img.onload = function () {
        var side = Math.min(img.naturalWidth || img.width, img.naturalHeight || img.height) || 256;
        var sx = ((img.naturalWidth || side) - side) / 2, sy = ((img.naturalHeight || side) - side) / 2;
        var c = document.createElement("canvas"); c.width = c.height = 256;
        var g = c.getContext("2d");
        g.fillStyle = "#ffffff"; g.fillRect(0, 0, 256, 256);
        g.drawImage(img, sx, sy, side, side, 0, 0, 256, 256);
        ok(c.toDataURL("image/png"));
      };
      img.onerror = function () { ko(new Error("Image illisible")); };
      reader.onload = function () { img.src = reader.result; };  // data: autorisé par la politique de sécurité
      reader.onerror = function () { ko(new Error("Image illisible")); };
      reader.readAsDataURL(file);
    });
  }

  function edit(r) {
    var v = r || { name: "", location: "", ssid: "", host: "", port: 8728, wan_interface: "ether1", code_length: 8, currency: "FCFA" };
    var logo = { changed: false, data: null };
    var lens = "";
    for (var n = 4; n <= 12; n++) lens += "<option value='" + n + "'" + (n === +v.code_length ? " selected" : "") + ">" + n + " chiffres</option>";
    var f = function (id, label, value, attrs, hint) {
      return "<div class='f'><label for='" + id + "'>" + label + "</label><input id='" + id + "' value='" + esc(value) + "' " + (attrs || "") + ">" +
        (hint ? "<div class='hint'>" + hint + "</div>" : "") + "</div>";
    };
    var body = "<form id='rForm' class='nr-form' autocomplete='off' novalidate>" +
      "<div class='f'><label for='rName'>" + ic("wifi") + " Nom du réseau <span class='req'>*</span></label>" +
      "<input id='rName' value='" + esc(v.name) + "' maxlength='40' placeholder='Ex : MON WIFIZONE' required></div>" +
      // nom imprimé sur les tickets : vide = le nom du réseau (il suit quand on renomme)
      f("rSsid", "Nom imprimé sur les tickets", r && v.ssid !== v.name ? v.ssid : "", "maxlength='32' placeholder='Vide : le nom du réseau'",
        "Laissez vide pour imprimer le nom du réseau ci-dessus") +
      "<div class='f'><label for='rLen'># Longueur du code</label><select id='rLen'>" + lens + "</select></div>" +
      "<div class='f'><span class='lbl'>" + ic("image") + " Logo du réseau</span>" +
      "<label class='logo-drop' id='logoDrop'><input type='file' id='rLogo' accept='image/png,image/jpeg,image/gif,image/svg+xml,image/webp' class='sr-only'>" +
      "<span class='logo-prev' id='logoPrev'>" + (r && r.has_logo ? "<img alt='' src='/api/routers/" + encodeURIComponent(r.id) + "/logo?v=" + Date.now() + "'>" : ic("upload")) + "</span>" +
      "<span><strong id='logoTxt'>" + (r && r.has_logo ? "Changer l'image" : "Choisir une image") + "</strong><small>PNG, JPG, GIF, SVG — recadrage carré</small></span></label>" +
      (r && r.has_logo ? "<button type='button' class='link link-muted' id='logoDel'>Retirer le logo</button>" : "") + "</div>" +
      "<div class='f'><label for='rCur'>" + ic("coins") + " Devise</label><input id='rCur' value='" + esc(v.currency || "FCFA") + "' maxlength='8' placeholder='FCFA'></div>" +
      "<label class='check-opt'><input type='checkbox' id='rHideVal'" + (r && r.hide_validity ? " checked" : "") + ">" +
      "<span>Cacher la validité sur les tickets imprimés<br><small class='muted'>Le ticket s'arrête toujours à la fin de sa validité : elle n'est simplement pas écrite.</small></span></label>" +
      "<label class='more-toggle'><input type='checkbox' id='rMore'> <span>Plus de paramètres</span></label>" +
      "<div class='form-grid form-grid-2' id='rMoreBox' hidden>" +
      f("rSsid", "Nom du Wi-Fi imprimé sur les cartes", r ? v.ssid : "", "maxlength='32' placeholder='Par défaut : le nom du réseau'") +
      f("rLoc", "Quartier / adresse", v.location || "", "maxlength='60' placeholder='ex : Katako, Niamey'") +
      f("rHost", "Adresse IP du routeur", r && !r.auto_host ? v.host : "", "inputmode='decimal' placeholder='Automatique'", "Vide = détectée à l'installation" + (r && r.auto_host && r.host ? " (actuelle : " + esc(r.host) + ")" : "")) +
      f("rPort", "Port API", v.port, "type='number' min='1' max='65535' inputmode='numeric'") +
      f("rWinbox", "Adresse Winbox (à distance)", v.winbox || "", "maxlength='80' placeholder='Par défaut : l\'adresse du routeur'", "Ex. 41.203.10.5:8291 — sera remplie automatiquement avec le VPS") +
      f("rWan", "Interface Internet", v.wan_interface || "ether1", "maxlength='32' placeholder='ether1, lte1, pppoe-out1…'", "Sert à mesurer le débit") +
      "</div></form><div class='notice' id='bsMsg' role='status'></div>";
    var foot = "<button class='btn-prev' type='button' data-close>" + ic("x") + " Annuler</button>" +
      (r ? "<button class='btn btn-danger' type='button' id='rDel'>Supprimer</button>" : "") +
      "<button class='btn btn-big' type='button' id='rSave'>" + ic("check") + (r ? " Enregistrer" : " Créer le routeur") + "</button>";
    sheet(r ? "Modifier " + r.name : "Nouveau routeur", "router", body, foot);
    $("rMore").addEventListener("change", function () { $("rMoreBox").hidden = !this.checked; });
    $("rLogo").addEventListener("change", function () {
      var file = this.files && this.files[0];
      if (!file) return;
      cropSquare(file).then(function (data) {
        logo = { changed: true, data: data };
        $("logoPrev").innerHTML = "<img alt='' src='" + data + "'>";
        $("logoTxt").textContent = file.name.length > 28 ? file.name.slice(0, 25) + "…" : file.name;
      }).catch(function (err) { msg("err", esc(err.message)); });
    });
    if ($("logoDel")) $("logoDel").addEventListener("click", function () {
      logo = { changed: true, data: null };
      $("logoPrev").innerHTML = ic("upload"); $("logoTxt").textContent = "Choisir une image"; this.hidden = true;
    });
    function save() {
      if (!$("rName").value.trim()) { msg("err", "Donnez un nom au réseau"); $("rName").focus(); return; }
      var data = { name: $("rName").value, code_length: +$("rLen").value, currency: $("rCur").value,
        ssid: $("rSsid").value, location: $("rLoc").value, host: $("rHost").value,
        port: +$("rPort").value || 8728, wan_interface: $("rWan").value, winbox: $("rWinbox").value,
        hide_validity: $("rHideVal").checked };
      var btn = $("rSave"); btn.disabled = true;
      api(r ? "/api/routers/" + encodeURIComponent(r.id) + "/update" : "/api/routers", data).then(function (res) {
        var id = r ? r.id : res.id;
        return (logo.changed ? api("/api/routers/" + encodeURIComponent(id) + "/logo", { image: logo.data }) : Promise.resolve())
          .then(function () { return load(); })
          .then(function () { if (r) close(); else install(byId(id), true); });
      }).catch(function (err) { msg("err", esc(err.message)); btn.disabled = false; });
    }
    $("rSave").addEventListener("click", save);
    $("rForm").addEventListener("submit", function (e) { e.preventDefault(); save(); });
    if (r) $("rDel").addEventListener("click", function () {
      var b = $("rDel");
      if (b.dataset.confirm !== "1") { b.dataset.confirm = "1"; b.textContent = "Confirmer ?"; return; }
      api("/api/routers/" + encodeURIComponent(r.id) + "/delete", {}).then(function () { close(); load(); })
        .catch(function (err) { msg("err", esc(err.message)); });
    });
  }

  // --- Winbox : ADER LINK l'ouvre sur ce PC, l'adresse du routeur déjà remplie ---------------------
  function copyOld(text) {
    var t = document.createElement("textarea"); t.value = text; document.body.appendChild(t); t.select();
    try { document.execCommand("copy"); } catch (e) { /* ignoré */ }
    t.remove();
  }
  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).catch(function () { copyOld(text); });
    }
    copyOld(text);
    return Promise.resolve();
  }
  function toast(text, ok) {
    var t = document.createElement("div");
    t.className = "toast" + (ok ? " toast-ok" : ""); t.setAttribute("role", "status"); t.textContent = text;
    document.body.appendChild(t);
    setTimeout(function () { t.remove(); }, 6000);
  }
  function winboxReady() { try { return localStorage.getItem("aderlink-winbox") === "1"; } catch (e) { return false; } }
  // Si Winbox s'ouvre, le navigateur perd la main (fenêtre « Ouvrir ? » ou Winbox devant).
  // Rien après 2,5 s : le bouton n'est pas activé sur ce PC -> on propose de l'activer.
  function launch(addr) {
    var left = false;
    var gone = function () { left = true; };
    window.addEventListener("blur", gone);
    document.addEventListener("visibilitychange", gone);
    location.href = "aderlink-winbox://" + encodeURIComponent(addr);
    toast("Ouverture de Winbox sur " + addr + "…", true);
    setTimeout(function () {
      window.removeEventListener("blur", gone);
      document.removeEventListener("visibilitychange", gone);
      if (left) return;
      try { localStorage.removeItem("aderlink-winbox"); } catch (e) { /* ignoré */ }
      copyText(addr);
      setupWinbox(addr, true);
    }, 2500);
  }
  // Accès à distance par le tunnel : Winbox et WebFig passent par le serveur en ligne
  function remote(r) {
    var x = r.remote;
    var row = function (label, value, open) {
      return "<div class='ra-row'><div class='ra-main'><div class='ra-label'>" + label + "</div><div class='ra-value mono'>" + esc(value) + "</div></div>" +
        "<button type='button' class='icon-btn ra-copy' data-copy='" + esc(value) + "' aria-label='Copier'>" + ic("copy") + "</button>" + (open || "") + "</div>";
    };
    sheet("Accès à distance — " + r.name, "winbox",
      "<p class='pane-sub'>Ouvrez ce routeur <strong>de n'importe où</strong>, même s'il est derrière une box : ADER LINK passe par le tunnel " + esc(x.kind) + ".</p>" +
      "<div class='ra-list'>" +
      row("Winbox", x.winbox, "<button type='button' class='btn btn-sm' id='raWb'>" + ic("winbox") + " Ouvrir</button>") +
      "<div class='ra-row ra-login'><div class='ra-main'><div class='ra-label'>Identifiant</div><div class='ra-value mono' id='lgUser'>" +
        (r.login_user ? esc(r.login_user) : "<span class='ra-empty'>pas encore créé</span>") + "</div></div>" +
        (r.login_user ? "<button type='button' class='icon-btn ra-copy' data-copy='" + esc(r.login_user) + "' aria-label='Copier l&#39;identifiant'>" + ic("copy") + "</button>" : "") + "</div>" +
      "<div class='ra-row ra-login'><div class='ra-main'><div class='ra-label'>Mot de passe</div><div class='ra-value mono' id='lgPass'>" +
        (r.login_user ? "••••••••" : "–") + "</div></div>" +
        (r.login_user ? "<button type='button' class='btn btn-sm btn-outline' id='lgShow'>Afficher</button>" +
          "<button type='button' class='icon-btn ra-copy' id='lgCopy' aria-label='Copier le mot de passe'>" + ic("copy") + "</button>" : "") + "</div>" +
      "<div class='ra-login-acts'><button type='button' class='link ra-login-edit' id='lgEdit'>" + (r.login_user ? "Changer le mot de passe" : "+ Créer mon accès Winbox sur ce MikroTik") + "</button>" +
        (r.login_user ? " · <button type='button' class='link' id='lgRemove'>Retirer cet accès</button>" : "") + "</div>" +
      "<form class='lg-form' id='lgForm' hidden autocomplete='off' novalidate>" +
        "<div class='f'><label for='lgU'>Identifiant</label><input id='lgU' maxlength='64' spellcheck='false' autocapitalize='off' value='" + esc(r.login_user || "") + "'></div>" +
        "<div class='f'><label for='lgP'>Mot de passe</label><input id='lgP' type='password' autocomplete='new-password'></div>" +
        "<details class='lg-also'><summary>Créer le même accès sur d'autres routeurs</summary><div class='lg-also-list'>" +
          S.routers.filter(function (o) { return o.id !== r.id; }).map(function (o) {
            return "<label class='check-opt'><input type='checkbox' name='lgAlso' value='" + esc(o.id) + "'><span>" + esc(o.name) + "</span></label>";
          }).join("") + "</div></details>" +
        "<p class='pane-sub'>ADER LINK crée ce compte sur le MikroTik. <strong>Votre mot de passe actuel ne change pas</strong> : les deux marchent.</p>" +
        "<div class='lg-acts'><button type='button' class='btn-prev' id='lgCancel'>Annuler</button><button type='submit' class='btn' id='lgSave'>Créer sur le MikroTik</button></div>" +
        "<ul class='lg-results' id='lgRes'></ul>" +
      "</form>" +
      row("WebFig (navigateur)", x.webfig, "<a class='btn btn-sm btn-outline' href='" + esc(x.webfig) + "' target='_blank' rel='noopener'>Ouvrir</a>") +
      row("Adresse dans le tunnel", x.tunnel, "") + "</div>" +
      "<h3 class='sub-h'>Appareils derrière ce routeur</h3>" +
      "<p class='pane-sub'>Antenne (Grandstream, Ubiquiti…), caméra, imprimante : ouvrez leur page de réglage de partout.</p>" +
      "<div class='ra-list' id='devList'></div>" +
      "<button type='button' class='btn btn-outline btn-block' id='devScan'>Rechercher les appareils sur ce routeur</button>" +
      "<div class='ra-list' id='devFound'></div>" +
      "<form class='dev-form' id='devForm' autocomplete='off' novalidate>" +
      "<div class='f'><label for='dName'>Nom</label><input id='dName' maxlength='40' placeholder='Ex : Antenne Grandstream'></div>" +
      "<div class='f'><label for='dIp'>Adresse IP locale</label><input id='dIp' inputmode='decimal' placeholder='Ex : 192.168.88.20'></div>" +
      "<div class='f'><label for='dProto'>Page</label><select id='dProto'><option value='http'>http</option><option value='https'>https</option></select></div>" +
      "<div class='f'><label for='dPort'>Port</label><input id='dPort' type='number' min='1' max='65535' placeholder='80'></div>" +
      "<button class='btn' type='submit' id='dAdd'>+ Ajouter</button></form>" +
      "<div class='notice' id='bsMsg' role='status'></div>" +
      "<div class='info-box'>Dans Winbox, collez l'adresse <strong class='mono'>" + esc(x.winbox) + "</strong> dans <strong>Connect To</strong>, puis l'identifiant et le mot de passe ci-dessus.<br>" +
      "<small>Gardez un mot de passe solide sur vos MikroTik : cette adresse est joignable depuis Internet.</small><br>" +
      "<button type='button' class='link' id='raWbSetup'>Winbox ne s'ouvre pas ? Activer le bouton sur ce PC</button></div>");
    $("raWbSetup").addEventListener("click", function () { setupWinbox(x.winbox); });
    // identifiants Winbox : le mot de passe n'arrive du serveur qu'au moment où on le demande
    var lgPw = null;
    var getPw = function () {
      return lgPw !== null ? Promise.resolve(lgPw) : api("/api/routers/" + encodeURIComponent(r.id) + "/login").then(function (d) { lgPw = d.password || ""; return lgPw; });
    };
    if ($("lgShow")) $("lgShow").addEventListener("click", function () {
      var b = this;
      if (b.dataset.on === "1") { $("lgPass").textContent = "••••••••"; b.dataset.on = ""; b.textContent = "Afficher"; return; }
      getPw().then(function (pw) { $("lgPass").textContent = pw || "(vide)"; b.dataset.on = "1"; b.textContent = "Cacher"; })
        .catch(function (e) { toast(e.message); });
    });
    if ($("lgCopy")) $("lgCopy").addEventListener("click", function () {
      getPw().then(function (pw) { copyText(pw); toast("Mot de passe copié", true); }).catch(function (e) { toast(e.message); });
    });
    $("lgEdit").addEventListener("click", function () {
      $("lgForm").hidden = false; this.hidden = true;
      if (r.login_user) getPw().then(function (pw) { $("lgP").value = pw; });
      $("lgU").focus();
    });
    $("lgCancel").addEventListener("click", function () { $("lgForm").hidden = true; $("lgEdit").hidden = false; });
    var lgShowResults = function (d) {
      d.results.forEach(function (x) { var o = byId(x.id); if (o && x.ok) o.login_user = d.user; });
      var mine = d.results.find(function (x) { return x.id === r.id; }) || {};
      if (d.results.length === 1 && mine.ok) { toast(mine.message, true); remote(r); return; }
      $("lgForm").hidden = false;
      $("lgRes").innerHTML = d.results.map(function (x) {
        return "<li class='" + (x.ok ? "ok" : "bad") + "'>" + (x.ok ? "✓ " : "✗ ") + "<b>" + esc(x.name) + "</b> — " + esc(x.message) + "</li>";
      }).join("");
      toast(d.done + " routeur(s) sur " + d.results.length + " : c'est fait", d.done === d.results.length);
    };
    if ($("lgRemove")) $("lgRemove").addEventListener("click", function () {
      var b = this;
      if (b.dataset.confirm !== "1") { b.dataset.confirm = "1"; b.textContent = "Confirmer : retirer cet accès ?"; return; }
      api("/api/routers/" + encodeURIComponent(r.id) + "/login", { remove: true }).then(function (d) {
        var mine = d.results[0] || {};
        if (mine.ok) { r.login_user = ""; toast(mine.message, true); remote(r); } else toast(mine.message);
      }).catch(function (err) { toast(err.message); });
    });
    $("lgForm").addEventListener("submit", function (e) {
      e.preventDefault();
      var also = Array.prototype.map.call(document.querySelectorAll("input[name=lgAlso]:checked"), function (c) { return c.value; });
      var user = $("lgU").value.trim(), pw = $("lgP").value, b = $("lgSave");
      b.disabled = true; b.textContent = "Création sur le MikroTik…";
      api("/api/routers/" + encodeURIComponent(r.id) + "/login", { user: user, password: pw, also: also })
        .then(lgShowResults).catch(function (err) { toast(err.message); })
        .then(function () { if ($("lgSave")) { $("lgSave").disabled = false; $("lgSave").textContent = "Créer sur le MikroTik"; } });
    });
    $("bsBody").onclick = function (e) {
      var c = e.target.closest("[data-copy]");
      if (c) { copyText(c.dataset.copy); toast(c.closest(".ra-login") ? "Identifiant copié" : "Adresse copiée", true); }
    };
    function devices(list) {
      r.devices = list;
      $("devList").innerHTML = list.length ? list.map(function (d) {
        return "<div class='ra-row'><div class='ra-main'><div class='ra-label'>" + esc(d.name) + " <span class='mono ra-ip'>" + esc(d.ip) + ":" + d.port + "</span></div>" +
          "<div class='ra-value mono'>" + esc(d.public) + "</div></div>" +
          "<button type='button' class='icon-btn ra-copy' data-copy='" + esc(d.public) + "' aria-label='Copier'>" + ic("copy") + "</button>" +
          "<a class='btn btn-sm btn-outline' href='" + esc(d.public) + "' target='_blank' rel='noopener'>Ouvrir</a>" +
          "<button type='button' class='icon-btn ra-copy' data-del='" + d.id + "' aria-label='Retirer " + esc(d.name) + "'>" + ic("trash") + "</button></div>";
      }).join("") : "<p class='pane-sub'>Aucun appareil pour l'instant.</p>";
    }
    devices(r.devices || []);
    $("devScan").addEventListener("click", function () {
      var b = this; b.disabled = true; b.textContent = "Recherche…";
      api("/api/routers/" + encodeURIComponent(r.id) + "/scan").then(function (d) {
        $("devFound").innerHTML = d.found.length ? "<p class='pane-sub'>Touchez un appareil pour le remplir ci-dessous :</p>" + d.found.map(function (f) {
          return "<button type='button' class='ra-row ra-pick' data-ip='" + esc(f.ip) + "' data-name='" + esc(f.name) + "' data-mac='" + esc(f.mac || "") + "'><div class='ra-main'>" +
            "<div class='ra-label'>" + esc(f.name || "Appareil sans nom") + "</div><div class='ra-value mono'>" + esc(f.ip) + (f.mac ? " · " + esc(f.mac) : "") + "</div></div>" +
            "<span class='btn btn-sm btn-outline'>Choisir</span></button>";
        }).join("") : "<p class='pane-sub'>Aucun appareil trouvé. Entrez l'adresse à la main.</p>";
      }).catch(function (err) { $("devFound").innerHTML = "<p class='pane-sub'>" + esc(err.message) + "</p>"; })
        .then(function () { b.disabled = false; b.textContent = "Rechercher les appareils sur ce routeur"; });
    });
    $("devFound").addEventListener("click", function (e) {
      var f = e.target.closest("[data-ip]");
      if (!f) return;
      $("dIp").value = f.dataset.ip;
      $("devForm").dataset.mac = f.dataset.mac || "";
      $("dName").value = f.dataset.name || "Antenne";
      if (/grandstream|gwn/i.test(f.dataset.name)) { $("dProto").value = "https"; $("dPort").placeholder = "443"; }
      $("dName").focus();
      $("devForm").scrollIntoView({ block: "nearest", behavior: "smooth" });
    });
    $("dProto").addEventListener("change", function () { $("dPort").placeholder = this.value === "https" ? "443" : "80"; });
    $("devForm").addEventListener("submit", function (e) {
      e.preventDefault();
      var b = $("dAdd"); b.disabled = true;
      api("/api/routers/" + encodeURIComponent(r.id) + "/devices", { name: $("dName").value, ip: $("dIp").value.trim(),
        proto: $("dProto").value, port: $("dPort").value || ($("dProto").value === "https" ? 443 : 80),
        mac: $("dIp").value.trim() && $("devForm").dataset.mac ? $("devForm").dataset.mac : "" })
        .then(function (d) { devices(d.devices); $("devForm").reset(); $("devForm").dataset.mac = ""; $("bsMsg").className = "notice";
          toast("Appareil ajouté : il s'ouvre maintenant de partout", true); })
        .catch(function (err) { var n = $("bsMsg"); n.className = "notice show notice-err"; n.textContent = err.message; })
        .then(function () { b.disabled = false; });
    });
    $("devList").addEventListener("click", function (e) {
      var del = e.target.closest("[data-del]");
      if (!del) return;
      if (del.dataset.confirm !== "1") { del.dataset.confirm = "1"; toast("Touchez encore pour retirer cet appareil"); return; }
      api("/api/routers/" + encodeURIComponent(r.id) + "/devices/" + del.dataset.del + "/delete", {}).then(function (d) { devices(d.devices); });
    });
    $("raWb").addEventListener("click", function () {
      copyText(x.winbox);
      if (winboxReady()) launch(x.winbox); else setupWinbox(x.winbox);
    });
  }
  function winbox(r, btn) {
    if (r.remote) { remote(r); return; }
    var addr = r.winbox || r.host;
    if (!addr) { toast("Ce routeur n'est pas encore installé."); return; }
    if (winboxReady()) { launch(addr); return; }
    if (btn) btn.disabled = true;
    api("/api/routers/" + encodeURIComponent(r.id) + "/winbox", {}).then(function (d) {
      if (d.ok) { toast(d.message, true); return; }
      copyText(addr);
      setupWinbox(addr);
    }).catch(function (err) { toast(err.message); })
      .then(function () { if (btn) btn.disabled = false; });
  }
  // Une seule fois par PC : on apprend à Windows à ouvrir Winbox depuis le navigateur
  function setupWinbox(addr, failed) {
    sheet("Ouvrir Winbox depuis ADER LINK", "winbox",
      (failed ? "<div class='notice show notice-err'>Winbox ne s'est pas ouvert : le bouton n'est pas encore activé sur ce PC. Faites les étapes ci-dessous (une seule fois).</div>" : "") +
      "<p class='pane-sub'>À faire <strong>une seule fois sur ce PC</strong> (Windows). Ensuite, le bouton Winbox ouvre Winbox directement, même à travers le lien d'ADER LINK.</p>" +
      "<ol class='wb-steps'><li><a class='btn btn-big btn-block' href='/winbox/activer-winbox.bat' download>" + ic("download") + " Télécharger le fichier d'activation</a></li>" +
      "<li>Ouvrez le fichier <strong>activer-winbox-aderlink.bat</strong>. Si Windows affiche « Windows a protégé votre ordinateur », cliquez sur <strong>Informations complémentaires</strong> puis <strong>Exécuter quand même</strong>.</li>" +
      "<li>Une fenêtre noire installe Winbox (s'il n'est pas déjà sur le PC) et affiche <strong>C'est fait</strong>. Fermez-la.</li>" +
      "<li>Cliquez ci-dessous sur <strong>C'est fait</strong>.</li></ol>" +
      "<div class='info-box'>En attendant, l'adresse du routeur est copiée : <strong class='mono'>" + esc(addr) + "</strong></div>",
      "<button class='btn-prev' type='button' data-close>Plus tard</button><button class='btn btn-big' type='button' id='wbDone'>" + ic("check") + " C'est fait</button>");
    $("wbDone").addEventListener("click", function () {
      try { localStorage.setItem("aderlink-winbox", "1"); } catch (e) { /* ignoré */ }
      close();
      launch(addr);
    });
  }

  // --- forfaits : on ouvre l'assistant de création sur ce routeur ------------------------------
  function forfaits(r) {
    try { localStorage.setItem("aderlink-zone", r.id); localStorage.removeItem("aderlink-roam"); } catch (e) { /* ignoré */ }
    location.href = "/tickets#forfait";
  }

  // --- anciens tickets (non créés par ADER LINK) : validité et expiration seulement -------------
  var DURS = [["", "Choisir…"], [3600, "1 heure"], [3 * 3600, "3 heures"], [6 * 3600, "6 heures"], [12 * 3600, "12 heures"],
    [86400, "24 heures"], [2 * 86400, "2 jours"], [3 * 86400, "3 jours"], [7 * 86400, "7 jours"], [15 * 86400, "15 jours"], [30 * 86400, "30 jours"]];
  function durTxt(v) {  // « 1d00:00:00 » -> « 24 heures », « 7d00:00:00 » -> « 7 jours », « 12:00:00 » -> « 12 heures »
    var m = /^(?:(\d+)d)?(\d+):(\d+):(\d+)$/.exec(v || "");
    if (!m) return v;
    var s = (+(m[1] || 0)) * 86400 + (+m[2]) * 3600 + (+m[3]) * 60;
    for (var i = DURS.length - 1; i > 0; i--) if (DURS[i][0] === s) return DURS[i][1];
    return s % 86400 === 0 ? s / 86400 + " jours" : s % 3600 === 0 ? s / 3600 + " heures" : Math.round(s / 60) + " minutes";
  }
  function oldTickets(r) {
    sheet("Anciens tickets — " + r.name, "clock", "<p class='pane-sub'>Lecture des profils du routeur…</p><div class='notice' id='bsMsg' role='status'></div>",
      "<button class='btn-prev' type='button' data-close>Fermer</button>");
    var url = "/api/routers/" + encodeURIComponent(r.id) + "/old-profiles";
    function show(d) {
      var rows = d.profiles.map(function (p) {
        var state = p.managed ? "<span class='pill pill-online'>● Validité " + esc(durTxt(p.validity)) + (p.price ? " · " + nf.format(p.price) + " F, dans les rapports" : "") + "</span>"
          : p.other_script ? "<span class='pill pill-pending'>● Script d'un autre système</span>" : "<span class='pill pill-unknown'>● Sans validité</span>";
        var k = esc(p.name);
        var cur = /^(?:(\d+)d)?(\d+):(\d+):(\d+)$/.exec(p.validity || ""), sec = cur ? (+(cur[1] || 0)) * 86400 + (+cur[2]) * 3600 + (+cur[3]) * 60 : 0;
        var unit = sec && sec % 86400 === 0 ? 86400 : sec && sec % 3600 === 0 ? 3600 : 60, num = sec ? sec / unit : "";
        return "<div class='old-row'>" +
          "<div class='old-head'><div class='rc-name'>" + k + "</div><div class='rc-meta'>" + (p.tickets == null ? "" : nf.format(p.tickets) + " ticket" + (p.tickets > 1 ? "s" : "")) + "</div></div>" +
          "<div class='old-state'>" + state + "</div>" +
          "<div class='old-grid'>" +
          "<div class='f'><label>Validité</label><input type='number' inputmode='numeric' min='1' max='999' placeholder='ex : 24' data-old-n='" + k + "' value='" + num + "'></div>" +
          "<div class='f'><label>&nbsp;</label><select data-old-u='" + k + "'>" + [[60, "minutes"], [3600, "heures"], [86400, "jours"]].map(function (o) {
            return "<option value='" + o[0] + "'" + (o[0] === (sec ? unit : 3600) ? " selected" : "") + ">" + o[1] + "</option>"; }).join("") + "</select></div>" +
          "<div class='f'><label>Prix (F)</label><input type='number' inputmode='numeric' min='0' placeholder='vide = sans rapport' data-old-p='" + k + "' value='" + (p.price || "") + "'></div>" +
          "<div class='f'><label>Point de vente</label><select data-old-pv='" + k + "'>" + (r.points_vente || []).map(function (v) {
            return "<option value='" + v.id + "'" + (v.id === p.pos_id ? " selected" : "") + ">" + esc(v.name) + "</option>"; }).join("") + "</select></div>" +
          "</div><div class='old-acts'>" + (p.managed ? "<button type='button' class='row-del show' data-old-del='" + k + "'>Retirer</button>" : "") +
          "<button type='button' class='btn btn-sm' data-old-set='" + k + "'>Appliquer</button></div></div>";
      }).join("");
      $("bsBody").innerHTML = "<p class='pane-sub'>Ces profils viennent d'un ancien système (Winbox, Mikhmon…). Tapez la validité (un nombre, puis minutes, heures ou jours) : " +
        "à la <strong>1re connexion</strong> d'un ticket, le compte à rebours démarre ; à la fin, ou quand ses Go / son temps sont consommés, " +
        "le ticket est <strong>désactivé puis supprimé 7 jours après</strong>. <strong>Avec un prix</strong>, ses tickets vont aussi dans les rapports " +
        "(vendus à leur 1re connexion), même ceux que vous continuez de créer dans l'ancien système : ADER LINK les prend toutes les 15 minutes. " +
        "Les tickets déjà utilisés avant ne sont pas comptés (déjà vendus par l'ancien système).</p>" +
        (d.ready ? "" : "<div class='info-box'>Ce routeur n'a pas encore les scripts d'ADER LINK : touchez <strong>Installer</strong> et recollez la ligne d'installation d'abord.</div>") +
        (rows ? "<div class='pv-list'>" + rows + "</div>" : "<p class='pane-sub'>Aucun ancien profil sur ce routeur.</p>") +
        "<p class='pane-sub small'>« Script d'un autre système » : il sera remplacé par celui d'ADER LINK. Un ticket déjà utilisé avant démarre son compte à rebours à sa prochaine connexion.</p>" +
        "<div class='notice' id='bsMsg' role='status'></div>";
    }
    api(url).then(show).catch(function (err) { $("bsBody").innerHTML = "<div class='notice err show'>" + esc(err.message) + "</div>"; });
    $("bsBody").onclick = function (e) {
      var set = e.target.closest("[data-old-set]"), del = e.target.closest("[data-old-del]");
      if (!set && !del) return;
      var name = (set || del).getAttribute(set ? "data-old-set" : "data-old-del");
      var body = { profile: name };
      if (set) {
        var key = name.replace(/'/g, "\\'");
        var n = $("bsBody").querySelector("[data-old-n='" + key + "']"), u = $("bsBody").querySelector("[data-old-u='" + key + "']");
        var secs = Math.round(+(n && n.value) * +(u && u.value));
        if (!secs || secs < 600) { msg("err", "Tapez la validité pour « " + esc(name) + " » (10 minutes au moins), ex : 24 heures ou 7 jours"); return; }
        body.validity_s = secs;
        var pr = $("bsBody").querySelector("[data-old-p='" + key + "']"), pv = $("bsBody").querySelector("[data-old-pv='" + key + "']");
        body.price = pr && pr.value ? +pr.value : 0;
        if (pv && pv.value) body.pos_id = +pv.value;
      } else body.remove = true;
      (set || del).disabled = true;
      api(url, body).then(function (d) {
        show(d);
        msg(d.import_error ? "err" : "ok", !set ? "Validité retirée de « " + esc(name) + " »" :
          "Validité appliquée sur « " + esc(name) + " »" + (body.price ? (d.import_error ? " — lecture des tickets impossible pour l'instant (" + esc(d.import_error) + "), réessayée toute seule dans 15 min"
            : " — " + nf.format(d.imported || 0) + " ticket(s) neufs enregistrés pour les rapports ; les nouveaux seront pris toutes les 15 min") : ""));
      })
        .catch(function (err) { (set || del).disabled = false; msg("err", esc(err.message)); });
    };
  }

  // --- points de vente -------------------------------------------------------------------------
  function pointsVente(r) {
    var list = r.points_vente.map(function (p) {
      return "<div class='pv-row'><span class='avatar av-orange' aria-hidden='true'>" + ic("store") + "</span>" +
        "<div class='rc-main'><div class='rc-name'>" + esc(p.name) + "</div><div class='rc-meta mono'>" + esc(p.code) + "</div></div>" +
        "<span class='pill pill-online'>● Actif</span>" +
        (r.points_vente.length > 1 ? "<button class='row-del show' type='button' data-pv-del='" + p.id + "'>Retirer</button>" : "") + "</div>";
    }).join("");
    sheet("Points de vente de " + r.name, "store",
      "<div class='pv-list'>" + list + "</div>" +
      "<form id='pvForm' class='pv-add' hidden><div class='f'><label for='pvName'>Nom du point de vente</label><input id='pvName' maxlength='40' placeholder='ex : Boutique Moussa' required></div></form>" +
      "<div class='notice' id='bsMsg' role='status'></div>",
      "<button class='btn-prev' type='button' data-close>Fermer</button><button class='btn btn-big' type='button' id='pvAdd'>+ Nouveau point</button>");
    $("pvAdd").addEventListener("click", function () {
      var form = $("pvForm");
      if (form.hidden) { form.hidden = false; $("pvAdd").textContent = "Enregistrer"; $("pvName").focus(); return; }
      form.requestSubmit ? form.requestSubmit() : form.dispatchEvent(new Event("submit"));
    });
    $("pvForm").addEventListener("submit", function (e) {
      e.preventDefault();
      api("/api/routers/" + encodeURIComponent(r.id) + "/pv", { name: $("pvName").value }).then(function () {
        return load().then(function () { pointsVente(byId(r.id)); });
      }).catch(function (err) { msg("err", esc(err.message)); });
    });
    $("bsBody").onclick = function (e) {
      var d = e.target.closest("[data-pv-del]");
      if (!d) return;
      if (d.dataset.confirm !== "1") { d.dataset.confirm = "1"; d.textContent = "Confirmer ?"; return; }
      api("/api/pv/" + d.dataset.pvDel + "/archive", {}).then(function () { return load().then(function () { pointsVente(byId(r.id)); }); });
    };
  }

  // --- connectés -----------------------------------------------------------------------------------
  function sessions(r) {
    sheet("Connectés sur " + r.name, "wifi", "<p class='pane-sub'>Chargement…</p>");
    api("/api/zones/" + encodeURIComponent(r.id) + "/sessions").then(function (d) {
      var list = (d.sessions || []).slice().sort(function (a, b) { return b.bytes_in - a.bytes_in; });
      $("bsBody").innerHTML = !d.online ? "<p class='pane-sub'>Le routeur ne répond pas pour l'instant.</p>"
        : !list.length ? "<p class='pane-sub'>Personne n'est connecté.</p>"
          : "<p class='pane-sub'>" + nf.format(list.length) + " connecté" + (list.length > 1 ? "s" : "") + "</p><div class='table-scroll'><table><thead><tr><th>Ticket</th><th>Adresse</th><th class='r'>Durée</th><th class='r'>Consommé</th></tr></thead><tbody>" +
          list.map(function (s) {
            var mo = (s.bytes_in + s.bytes_out) / 1e6;
            return "<tr><td class='mono'>" + esc(s.user) + "</td><td class='mono'>" + esc(s.ip) + "</td><td class='r num'>" + duration(s.uptime_s) +
              "</td><td class='r num'>" + (mo >= 1000 ? nf.format(Math.round(mo / 100) / 10) + " Go" : nf.format(Math.round(mo)) + " Mo") + "</td></tr>";
          }).join("") + "</tbody></table></div>";
    });
  }

  // --- installer ---------------------------------------------------------------------------------
  var watch = null;
  function install(r, fresh) {
    sheet((fresh ? "Routeur créé — " : "Installer ") + r.name, "terminal", "<p class='pane-sub'>Préparation du script…</p>");
    api("/api/routers/" + encodeURIComponent(r.id) + "/install").then(function (d) {
      var warn = /^127\./.test(d.server_ip) && r.installed ? "<div class='notice show notice-err'>Ce PC n'a pas pu trouver son adresse sur le réseau du routeur. Vérifiez l'adresse IP du routeur.</div>" : "";
      $("bsBody").innerHTML =
        "<div class='info-box'><strong>Une seule ligne à coller.</strong><br>Le routeur télécharge sa configuration, crée le compte « aderlink » et ouvre l'API uniquement pour ce serveur (" + esc(d.server_ip) + ").</div>" + warn +
        "<label class='q-label' for='script'>Script d'installation</label>" +
        "<textarea id='script' class='script' readonly rows='4'>" + esc(d.line) + "</textarea>" +
        "<div class='hint'>Touchez le texte pour tout sélectionner, puis copiez.</div>" +
        "<button class='btn btn-big btn-block' type='button' id='copy'>" + ic("copy") + " Copier le script</button>" +
        "<div class='info-box'><strong>Comment faire</strong><ol><li>Ouvrir <strong>Winbox</strong> et se connecter au routeur</li><li>Aller dans <strong>New Terminal</strong></li>" +
        "<li>Coller la ligne, puis <strong>Entrée</strong></li><li>C'est tout : le routeur se signale tout seul et apparaît <strong>En ligne</strong> ici</li></ol></div>" +
        "<div class='wait-box' id='waitBox'>" + (r.installed ? "" : "<span class='spin' aria-hidden='true'></span> En attente du routeur…") + "</div>" +
        "<div class='info-box ok-box'><strong>Ce que le routeur installe</strong><ul>" +
        "<li><strong>L'accès d'ADER LINK</strong> : le compte « aderlink » (lecture, écriture, API — pas de Winbox ni SSH), l'API ouverte seulement pour " + esc(d.server_ip) + "</li>" +
        "<li><strong>Vos profils</strong> : un profil hotspot « AL-… » par profil ADER LINK, avec sa vitesse et ses appareils</li>" +
        "<li><strong>L'expiration des tickets</strong> : à la 1re connexion, le routeur lance le compte à rebours et supprime le ticket à la fin, même si ADER LINK est éteint</li>" +
        "<li><strong>La liaison</strong> : le routeur se signale à ADER LINK toutes les 5 minutes</li>" +
        (d.tunnel ? "<li><strong>Le tunnel sécurisé</strong> vers le serveur en ligne (adresse du routeur : " + esc(d.tunnel) + ") — RouterOS 7 nécessaire</li>" : "") + "</ul>" +
        "Dans Winbox, vous verrez <strong>ADER LINK</strong> dans <strong>System → Scheduler</strong> et <strong>aderlink-start</strong>, <strong>aderlink-end</strong>, <strong>aderlink-logout</strong>, <strong>aderlink-ping</strong> dans <strong>System → Scripts</strong>.<br>" +
        "<small>Déjà installé ? Recollez la ligne après avoir ajouté des profils : c'est sans danger.</small></div>" +
        "<div class='notice' id='bsMsg' role='status'></div>";
      $("bsFoot").innerHTML = "<button class='btn-prev' type='button' data-close>Fermer</button><button class='btn btn-big' type='button' id='verify'>Vérifier la connexion</button>";
      clearInterval(watch);
      if (!r.installed) watch = setInterval(function () {
        if ($("bs").hidden || !$("waitBox")) { clearInterval(watch); return; }
        api("/api/routers").then(function (d) {
          var now = d.routers.find(function (x) { return x.id === r.id; });
          if (now && now.installed) {
            clearInterval(watch);
            $("waitBox").className = "wait-box ok";
            $("waitBox").innerHTML = ic("check") + " Routeur détecté (" + esc(now.host) + "). Installation réussie !";
            S.routers = d.routers; render();
          }
        });
      }, 3000);
      $("script").addEventListener("focus", function () { this.select(); });
      $("script").addEventListener("click", function () { this.select(); });
      $("copy").addEventListener("click", function () {
        var t = $("script"), b = this;
        var done = function () { b.innerHTML = ic("check") + " Copié !"; setTimeout(function () { b.innerHTML = ic("copy") + " Copier le script"; }, 2000); };
        if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(t.value).then(done);
        else { t.select(); try { document.execCommand("copy"); done(); } catch (e) { /* sélection manuelle */ } }
      });
      $("verify").addEventListener("click", function () {
        var b = this; b.disabled = true; b.textContent = "Vérification…";
        api("/api/routers/" + encodeURIComponent(r.id) + "/test", {}).then(function (t) {
          msg(t.ok ? "ok" : "err", esc(t.ok ? "✓ " + t.message : "Pas encore connecté : " + t.message));
          if (t.ok) load();
        }).catch(function (err) { msg("err", esc(err.message)); })
          .then(function () { b.disabled = false; b.textContent = "Vérifier"; });
      });
    }).catch(function (err) { $("bsBody").innerHTML = "<p class='pane-sub'>" + esc(err.message) + "</p>"; });
  }

  load().then(function () {
    if (location.hash === "#nouveau" && S.canWrite) { history.replaceState(null, "", "/routeurs"); $("addBtn").click(); }
  });
  setInterval(function () { if (!document.hidden && $("bs").hidden) load(); }, 30000);
})();
