/* Sin scripts en línea: la CSP solo permite archivos propios. */
(function () {
  "use strict";
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };
  var fmtMoney = function (n) { return "$ " + Math.round(n || 0).toString().replace(/\B(?=(\d{3})+(?!\d))/g, "."); };

  // ---------------------------------------------------------------- PWA
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", function () { navigator.serviceWorker.register("/sw.js", { scope: "/" }); });
  }
  var installEvt = null, installBtn = $("#btn-install");
  window.addEventListener("beforeinstallprompt", function (e) {
    e.preventDefault(); installEvt = e;
    if (installBtn) installBtn.classList.remove("hidden");
  });
  if (installBtn) installBtn.addEventListener("click", function () {
    if (!installEvt) return;
    installEvt.prompt();
    installEvt.userChoice.then(function () { installEvt = null; installBtn.classList.add("hidden"); });
  });
  window.addEventListener("appinstalled", function () { if (installBtn) installBtn.classList.add("hidden"); });

  // Confirmaciones declarativas: <form data-confirm="¿Seguro?">
  document.addEventListener("submit", function (e) {
    var msg = e.target.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) e.preventDefault();
  });

  // Impresión declarativa: <button data-print> y <body data-autoprint> (la CSP no permite scripts en línea)
  $$("[data-print]").forEach(function (el) { el.addEventListener("click", function () { window.print(); }); });
  if (document.body.hasAttribute("data-autoprint")) window.addEventListener("load", function () { setTimeout(window.print, 300); });

  // Auto-envío de filtros
  $$("[data-autosubmit]").forEach(function (el) {
    el.addEventListener("change", function () { el.form.submit(); });
  });

  // Seleccionar todo en conciliación
  var all = $("#select-all");
  if (all) all.addEventListener("change", function () {
    $$("input[name=payment_id]").forEach(function (c) { c.checked = all.checked; });
  });

  // ---------------------------------------------------------------- consola del vigilante
  var plate = $("#plate");
  if (plate) {
    var info = $("#lookup"), kindBox = $("#visitor-fields"), btn = $("#btn-entry"), timer = null;
    var spaceSel = $("#space_id"), kindInput = $("#kind");
    var visitorSpaces = JSON.parse($("#visitor-spaces-data").textContent);

    var fillSpaces = function (list, selected) {
      spaceSel.innerHTML = "";
      var auto = document.createElement("option");
      auto.value = ""; auto.textContent = "Asignar automáticamente";
      spaceSel.appendChild(auto);
      list.forEach(function (s) {
        var o = document.createElement("option");
        o.value = s.id; o.textContent = s.label || s.code;
        if (selected && String(selected) === String(s.id)) o.selected = true;
        spaceSel.appendChild(o);
      });
    };
    var currentType = function () { var c = $("input[name=vehicle_type]:checked"); return c ? c.value : "car"; };
    var showVisitor = function () {
      kindBox.classList.remove("hidden");
      kindInput.value = "visitor";
      fillSpaces(visitorSpaces[currentType()] || []);
    };
    $$("input[name=vehicle_type]").forEach(function (r) {
      r.addEventListener("change", function () { if (kindInput.value === "visitor") showVisitor(); });
    });

    var setInfo = function (cls, html) { info.className = "lookup " + cls; info.innerHTML = html; };
    var esc = function (s) { var d = document.createElement("div"); d.textContent = s == null ? "" : s; return d.innerHTML; };

    var lookup = function () {
      var p = plate.value.replace(/[^A-Za-z0-9]/g, "").toUpperCase();
      plate.value = p;
      kindBox.classList.add("hidden"); btn.disabled = true; kindInput.value = "";
      if (p.length < 3) { setInfo("", "Digite la placa del vehículo."); return; }
      fetch(plate.dataset.url + "?plate=" + encodeURIComponent(p), { credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (plate.value !== p) return;
          if (d.open_session_id) {
            setInfo("bad", "<strong>" + esc(d.plate) + " ya está dentro</strong> desde " + esc(d.entry_at) +
              (d.space ? " (parqueadero " + esc(d.space) + ")" : "") +
              '.<br><a class="btn btn-primary btn-sm" href="' + plate.dataset.exitUrl.replace("/0/", "/" + d.open_session_id + "/") + '">Registrar salida</a>');
            return;
          }
          if (d.registered) {
            if (!d.active) { setInfo("bad", "<strong>Residente o vehículo inactivo.</strong> Contacte a la administración."); return; }
            kindInput.value = "resident";
            fillSpaces(d.spaces || [], null);
            var assigned = d.assigned_space ? " · asignado: <strong>" + esc(d.assigned_space) + "</strong>" : "";
            setInfo("ok", "<strong>Residente:</strong> " + esc(d.resident) + " (" + esc(d.location) + ")<br>" +
              esc(d.type_label) + " " + esc(d.brand) + assigned);
            $$("input[name=vehicle_type]").forEach(function (r) { r.checked = r.value === d.vehicle_type; });
            kindBox.classList.add("hidden");
            btn.disabled = false;
            var wrap = $("#space-wrap"); wrap.classList.remove("hidden");
          } else if (d.valid) {
            setInfo("", "<strong>Visitante</strong> (placa no registrada). Seleccione el tipo de vehículo.");
            showVisitor();
            $("#space-wrap").classList.remove("hidden");
            btn.disabled = false;
          } else {
            setInfo("bad", "Placa no válida (3 a 10 letras o números).");
          }
        })
        .catch(function () { setInfo("bad", "No se pudo consultar la placa. Revise la conexión."); });
    };
    plate.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(lookup, 250); });
    plate.focus();

    // Filtro rápido de la lista "dentro del conjunto"
    var qf = $("#inside-filter");
    if (qf) qf.addEventListener("input", function () {
      var q = qf.value.toUpperCase().replace(/[^A-Z0-9]/g, "");
      $$("#inside-table tbody tr").forEach(function (tr) { tr.style.display = tr.dataset.plate.indexOf(q) >= 0 ? "" : "none"; });
    });
  }

  // ---------------------------------------------------------------- dashboard
  var dash = $("#dash-data");
  if (dash && window.Chart) {
    var cssBlue = "#1f4e8c";
    var mk = function (id, cfg) { var el = document.getElementById(id); if (el) return new Chart(el, cfg); };
    var charts = {};
    var methodNames = JSON.parse(dash.dataset.methods);
    var draw = function (d) {
      Object.keys(charts).forEach(function (k) { charts[k].destroy(); });
      var common = { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } } };
      charts.income = mk("ch-income", { type: "bar", data: { labels: d.income.labels, datasets: [{ label: "Recaudo", data: d.income.values, backgroundColor: cssBlue, borderRadius: 4 }] },
        options: Object.assign({}, common, { scales: { y: { beginAtZero: true, ticks: { callback: fmtMoney } } }, plugins: { legend: { display: false }, tooltip: { callbacks: { label: function (c) { return fmtMoney(c.parsed.y); } } } } }) });
      charts.occ = mk("ch-occ", { type: "line", data: { labels: d.occupancy.labels, datasets: [{ label: "% ocupación", data: d.occupancy.values, borderColor: cssBlue, backgroundColor: "rgba(31,78,140,.12)", fill: true, tension: .3 }] },
        options: Object.assign({}, common, { scales: { y: { beginAtZero: true, max: 100, ticks: { callback: function (v) { return v + "%"; } } } } }) });
      charts.hours = mk("ch-hours", { type: "bar", data: { labels: d.hours.labels, datasets: [{ label: "Ingresos", data: d.hours.values, backgroundColor: "#8fb0d9", borderRadius: 3 }] }, options: common });
      var sp = d.spaces;
      charts.spaces = mk("ch-spaces", { type: "doughnut", data: { labels: Object.keys(sp), datasets: [{ data: Object.values(sp), backgroundColor: ["#d9534f", "#3f9d6b", "#e0a52b", "#9aa4b2"] }] },
        options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: "bottom" } } } });
      var ml = Object.keys(d.methods);
      charts.methods = mk("ch-methods", { type: "doughnut", data: { labels: ml.map(function (m) { return methodNames[m] || m; }), datasets: [{ data: ml.map(function (m) { return d.methods[m]; }), backgroundColor: ["#1f4e8c", "#6c93c9", "#b9cbe6"] }] },
        options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: "bottom" }, tooltip: { callbacks: { label: function (c) { return c.label + ": " + fmtMoney(c.parsed); } } } } } });
    };
    var load = function () {
      fetch(dash.dataset.url, { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (d) {
        draw(d);
        var k = d.kpis;
        $$("[data-kpi]").forEach(function (el) {
          var v = k[el.dataset.kpi];
          el.textContent = el.dataset.fmt === "money" ? fmtMoney(v) : el.dataset.fmt === "pct" ? v + "%" : v;
        });
      });
    };
    load();
    setInterval(load, 60000);
  }
})();
