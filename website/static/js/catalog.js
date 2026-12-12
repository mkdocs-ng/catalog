// Search, filters and sorting for the catalog's card grids (storefront.py), and
// the copy buttons on project pages. Without JavaScript every card still shows
// and links to its project page; the home page's search form goes to all/.
(function () {
  "use strict";
  var doc = document;
  var $ = function (sel, root) { return (root || doc).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || doc).querySelectorAll(sel)); };

  // Copy buttons: install command, badge Markdown.
  $$(".cg-copy[data-copy]").forEach(function (button) {
    button.addEventListener("click", function () {
      if (!navigator.clipboard) return;
      navigator.clipboard.writeText(button.dataset.copy).then(function () {
        button.classList.add("is-copied");
        setTimeout(function () { button.classList.remove("is-copied"); }, 1600);
      });
    });
  });

  // On phones the All projects filters start folded.
  $$(".cg-rail-box[open]").forEach(function (box) {
    if (matchMedia("(max-width: 860px)").matches) box.open = false;
  });

  // Ranked lists (boards.py): a box that filters the rows of its section.
  $$("input[data-filter]").forEach(function (input) {
    var section = input.closest("section") || doc;
    var rows = $$("[data-rows] > li", section);
    var empty = $("[data-empty]", section);
    input.addEventListener("input", function () {
      var words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
      var shown = 0;
      rows.forEach(function (li) {
        var text = li.dataset.text || "";
        var hit = words.every(function (w) { return text.indexOf(w) !== -1; });
        li.hidden = !hit;
        if (hit) shown++;
      });
      if (empty) empty.hidden = shown > 0;
    });
  });
  var filterBox = $("input[data-filter]");
  if (filterBox && !$("input[data-q]")) {
    doc.addEventListener("keydown", function (e) {
      if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey) return;
      var t = e.target;
      if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
      e.preventDefault();
      filterBox.focus();
    });
  }

  var root = $("[data-browse]");
  var gridEl = root && $("[data-grid]", root);
  if (!gridEl) return;

  var cards = $$(".cg-card", gridEl);
  var baseLimit = Number(root.dataset.limit) || 0;
  var limit = baseLimit;
  var syncUrl = root.hasAttribute("data-url");
  var search = $("input[data-q]");
  var count = $("[data-count]");
  var empty = $("[data-empty]", root);
  var showAll = $("[data-show-all]", root);
  var showMore = $("[data-show-more]", root);
  var state = { q: "", category: "", type: "", works: "", active: "", sort: "popular" };
  var KEYS = { used: "used", rising: "rising", released: "released", stars: "stars" };

  function sortCards(list) {
    var key = KEYS[state.sort];
    return list.slice().sort(function (a, b) {
      if (key) {
        var d = Number(b.dataset[key]) - Number(a.dataset[key]);
        if (d) return d;
      }
      return Number(a.dataset.i) - Number(b.dataset.i);
    });
  }

  function matches(card, words) {
    var d = card.dataset;
    if (state.category && d.cat !== state.category) return false;
    if (state.type && d.type !== state.type) return false;
    if (state.works && (" " + d.works + " ").indexOf(" " + state.works + " ") === -1) return false;
    if (state.active && d.active !== "1") return false;
    if (state.sort === "rising" && Number(d.rising) <= 0) return false;
    if (!card._text) card._text = (card.textContent + " " + (d.q || "")).toLowerCase();
    for (var i = 0; i < words.length; i++) if (card._text.indexOf(words[i]) === -1) return false;
    return true;
  }

  function query() {
    var params = new URLSearchParams();
    Object.keys(state).forEach(function (k) {
      if (state[k] && !(k === "sort" && state[k] === "popular")) params.set(k, state[k]);
    });
    return params.toString();
  }

  function apply() {
    var words = state.q.toLowerCase().split(/\s+/).filter(Boolean);
    var shown = sortCards(cards).filter(function (card) { return matches(card, words); });
    var visible = limit ? shown.slice(0, limit) : shown;
    var on = new Set(visible);
    sortCards(cards).forEach(function (card) {
      card.hidden = !on.has(card);
      gridEl.appendChild(card);
    });
    if (empty) empty.hidden = shown.length > 0;
    if (count) count.textContent = shown.length === cards.length ? cards.length + " projects" : shown.length + " of " + cards.length + " projects";
    if (showMore) showMore.hidden = !limit || shown.length <= limit;
    if (showAll) {
      var q = query();
      showAll.href = showAll.getAttribute("href").split("?")[0] + (q ? "?" + q : "");
      showAll.firstChild.nodeValue = q ? "See all " + shown.length + " matches " : "Show all " + cards.length + " projects ";
      showAll.hidden = shown.length <= limit && !q;
    }
    if (syncUrl) history.replaceState(null, "", location.pathname + (query() ? "?" + query() : "") + location.hash);
  }

  function press(selector, attr, value) {
    $$(selector).forEach(function (el) { el.setAttribute("aria-pressed", String(el.getAttribute(attr) === value)); });
  }

  function set(key, value) {
    state[key] = value || "";
    limit = baseLimit;
    if (key === "category") press("[data-cat]", "data-cat", state.category);
    if (key === "sort") {
      press("[data-sort]", "data-sort", state.sort);
      $$("select[data-sort-select]").forEach(function (s) { s.value = state.sort; });
    }
    apply();
  }

  // Controls
  $$("[data-cat]").forEach(function (el) {
    el.addEventListener("click", function () { set("category", el.dataset.cat); });
  });
  $$("[data-more-toggle]").forEach(function (el) {
    el.addEventListener("click", function () { el.parentNode.classList.toggle("cg-chips--all"); });
  });
  $$("[data-sort]").forEach(function (el) {
    el.addEventListener("click", function () { set("sort", el.dataset.sort); });
  });
  $$("select[data-sort-select]").forEach(function (el) {
    el.addEventListener("change", function () { set("sort", el.value); });
  });
  $$("select[data-type], input[data-type-radio]").forEach(function (el) {
    el.addEventListener("change", function () { set("type", el.value); });
  });
  $$("select[data-works], input[data-works-radio]").forEach(function (el) {
    el.addEventListener("change", function () { set("works", el.value); });
  });
  $$("input[data-active]").forEach(function (el) {
    el.addEventListener("change", function () { set("active", el.checked ? "1" : ""); });
  });
  if (search) {
    search.addEventListener("input", function () { set("q", search.value.trim()); });
    search.form.addEventListener("submit", function (e) {
      e.preventDefault();
      search.blur();
      root.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }
  if (showMore) {
    showMore.addEventListener("click", function () { limit += baseLimit; apply(); });
  }
  // "/" focuses the search, as on most catalogs.
  doc.addEventListener("keydown", function (e) {
    if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey || !search) return;
    var t = e.target;
    if (t && (t.isContentEditable || /^(input|textarea|select)$/i.test(t.tagName))) return;
    e.preventDefault();
    search.focus();
  });

  // Start from the address: ?q=, ?category=, ?type=, ?works=, ?active=1, ?sort=.
  var params = new URLSearchParams(location.search);
  if (params.get("ng") === "1" && !params.get("works")) params.set("works", "ng"); // old links
  Object.keys(state).forEach(function (k) {
    var v = params.get(k);
    if (v === null) return;
    state[k] = v;
  });
  if (search) search.value = state.q;
  press("[data-cat]", "data-cat", state.category);
  press("[data-sort]", "data-sort", state.sort);
  $$("select[data-sort-select]").forEach(function (s) { s.value = state.sort; });
  $$("select[data-type]").forEach(function (s) { s.value = state.type; });
  $$("select[data-works]").forEach(function (s) { s.value = state.works; });
  $$("input[data-type-radio]").forEach(function (r) { r.checked = r.value === state.type; });
  $$("input[data-works-radio]").forEach(function (r) { r.checked = r.value === state.works; });
  $$("input[data-active]").forEach(function (c) { c.checked = state.active === "1"; });
  // A chosen category hidden behind "More" stays visible.
  var chosen = state.category && $('.cg-chip[data-cat="' + state.category + '"][data-more]');
  if (chosen) chosen.parentNode.classList.add("cg-chips--all");
  apply();
})();
