const $ = (id) => document.getElementById(id);
const fmt = new Intl.NumberFormat("es-UY");
const timeFmt = new Intl.DateTimeFormat("es-UY", {
  timeZone: "America/Montevideo", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit"
});
const stamp = (time) => time ? timeFmt.format(new Date(time * 1000)) : "pendiente";
const roles = { leader: "Líder", coLeader: "Sublíder", elder: "Veterano", member: "Miembro" };

function playerCell(player) {
  const cell = document.createElement("td");
  const tag = document.createElement("span");
  tag.className = "player-tag";
  tag.textContent = player.tag;
  cell.append(player.name, tag);
  return cell;
}

function row(...values) {
  const tr = document.createElement("tr");
  for (const value of values) {
    if (value instanceof HTMLElement) {
      tr.append(value);
    } else {
      const td = document.createElement("td");
      td.textContent = value;
      tr.append(td);
    }
  }
  return tr;
}

const theme = $("site-theme");
if (theme) {
  const setTheme = (light) => {
    document.body.classList.toggle("theme-light", light);
    document.body.classList.toggle("theme-dark", !light);
    theme.setAttribute("aria-pressed", String(!light));
    theme.textContent = light ? "Modo oscuro" : "Modo claro";
  };

  try {
    const choice = localStorage.getItem("site-theme") ?? localStorage.getItem("clan-theme");
    setTheme(choice !== "dark");
  } catch {
    setTheme(true);
  }
  theme.addEventListener("click", () => {
    const light = theme.getAttribute("aria-pressed") === "true";
    setTheme(light);
    try {
      localStorage.setItem("site-theme", light ? "light" : "dark");
    } catch {
      // The current page still uses the selected theme.
    }
  });
}

const railToggle = $("rail-toggle");
if (railToggle) {
  railToggle.addEventListener("click", () => {
    const open = railToggle.closest(".release-rail").classList.toggle("rail-expanded");
    railToggle.setAttribute("aria-expanded", String(open));
  });
}

const passwordToggle = $("show-password");
if (passwordToggle) {
  passwordToggle.addEventListener("click", () => {
    const input = $(passwordToggle.getAttribute("aria-controls"));
    const visible = input.type === "password";
    input.type = visible ? "text" : "password";
    passwordToggle.toggleAttribute("data-visible", visible);
    passwordToggle.setAttribute("aria-label", visible ? "Ocultar contraseña" : "Mostrar contraseña");
  });
}

if ($("dashboard")) {
  const root = $("dashboard");
  const rankingPanel = root.querySelector(".ranking-panel");
  const metrics = JSON.parse(rankingPanel.dataset.metrics);
  let metric = rankingPanel.dataset.metric;
  const date = $("date-filter");
  let latest = 0;
  let members = [];
  let rankingFilter;
  let rankingSignature;
  let requestedFilter;
  const families = [...root.querySelectorAll("[data-ranking-family]")];
  const classicRankings = [...root.querySelectorAll("[data-ranking-classic]")];
  const rankingPeriods = [...root.querySelectorAll("[data-ranking-period]")];
  let rankingPeriod = metric.endsWith("-mensual") ? "mensual" : "semanal";
  const motion = matchMedia("(prefers-reduced-motion: reduce)");

  const dialog = $("deck-dialog");
  let deckOpener;
  function closeDeck() {
    if (!dialog.open) return;
    if (typeof dialog.close === "function") dialog.close();
    else dialog.removeAttribute("open");
    deckOpener?.focus();
  }
  $("deck-close").addEventListener("click", closeDeck);
  dialog.addEventListener("cancel", event => {
    event.preventDefault();
    closeDeck();
  });
  dialog.addEventListener("close", () => deckOpener?.focus());

  function showDeck(player, decks, opener) {
    deckOpener = opener;
    $("deck-title").textContent = (decks.length === 1 ? "Mazo de " : "Mazos de ") + player.name;
    const picker = $("deck-picker");
    function select(index) {
      const deck = decks[index];
      $("deck-uses").textContent = deck.uses + " usos · último registro: " + stamp(deck.observed);
      [...picker.children].forEach((button, i) => button.setAttribute("aria-pressed", String(i === index)));
      $("deck-cards").replaceChildren(...deck.cards.map(card => {
        const item = document.createElement("li");
        const placeholder = document.createElement("span");
        placeholder.className = "missing-art";
        placeholder.textContent = "Sin imagen";
        if (card.image) {
          const art = document.createElement("img");
          art.src = card.image;
          art.alt = "";
          art.addEventListener("error", () => art.replaceWith(placeholder), {once: true});
          item.append(art);
        } else {
          item.append(placeholder);
        }
        const name = document.createElement("span");
        name.textContent = card.name;
        item.append(name);
        return item;
      }));
    }
    picker.replaceChildren(...(decks.length === 1 ? [] : decks.map((_, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary";
      button.textContent = "Mazo " + (index + 1);
      button.addEventListener("click", () => select(index));
      return button;
    })));
    select(0);
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    $("deck-close").focus();
  }

  function showScore(player) {
    $("score-title").textContent = "Puntos de " + player.name;
    const breakdown = [
      ["Donaciones", player.donation_points],
      ["Batallas del río", player.river_points],
      ["Mazos de guerra usados", player.deck_points],
      ["Misiones", player.award_points],
      ["Total", player.score],
    ];
    $("score-facts").replaceChildren(...breakdown.map(([label, points]) => {
      const item = document.createElement("div");
      const title = document.createElement("dt");
      const value = document.createElement("dd");
      title.textContent = label;
      value.textContent = fmt.format(points) + " pts";
      item.append(title, value);
      return item;
    }));
    $("score-dialog").showModal();
  }

  function drawRanking(ranking, filter) {
    const signature = JSON.stringify(ranking);
    if (rankingFilter === filter && rankingSignature === signature) return;

    const bars = $("ranking-bars");
    const podium = $("ranking-podium");
    const previous = rankingFilter === filter && !motion.matches ? new Map(
      [...bars.children].map(item => [item.dataset.player, {
        top: item.getBoundingClientRect().top,
        score: Number(item.dataset.score)
      }])
    ) : new Map();
    rankingFilter = filter;
    rankingSignature = signature;
    const leaders = ranking.slice(0, 10);
    $("ranking-visual").hidden = !leaders.length;
    const maximum = Math.max(1, ...leaders.map(p => p.score));
    podium.replaceChildren(...leaders.slice(0, 3).map(p => {
      const card = document.createElement("li");
      const place = document.createElement("span");
      const name = document.createElement("span");
      const score = document.createElement("strong");
      place.className = "podium-place";
      place.textContent = p.position + "º";
      name.textContent = p.name;
      score.textContent = fmt.format(p.score);
      card.dataset.player = p.tag;
      card.append(place, name);
      const decks = p.podium_decks || [];
      card.append(score);
      if (decks.length) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "secondary";
        button.textContent = decks.length === 1 ? "Ver mazo" : "Ver " + decks.length + " mazos";
        button.setAttribute("aria-label", button.textContent + " de " + p.name);
        button.addEventListener("click", () => showDeck(p, decks, button));
        card.append(button);
      }
      return card;
    }));
    bars.replaceChildren(...leaders.map(p => {
      const item = document.createElement("li");
      const name = document.createElement("span");
      const bar = document.createElement("progress");
      const score = document.createElement("strong");
      item.dataset.player = p.tag;
      item.dataset.score = p.score;
      name.textContent = p.position + ". " + p.name;
      bar.max = maximum;
      bar.value = p.score;
      bar.setAttribute("aria-hidden", "true");
      score.textContent = fmt.format(p.score);
      item.append(name, bar, score);
      return item;
    }));
    const activity = metric.startsWith("participacion-");
    $("ranking-rows").replaceChildren(...ranking.map(p => {
      let score = fmt.format(p.score);
      if (activity) {
        const cell = document.createElement("td");
        const button = document.createElement("button");
        button.className = "secondary";
        button.type = "button";
        button.textContent = score + " pts";
        button.setAttribute("aria-label", "Ver desglose de " + p.name);
        button.addEventListener("click", () => showScore(p));
        cell.append(button);
        score = cell;
      }
      const values = [p.position, playerCell(p), score];
      if (activity) values.push(
        fmt.format(p.donations) + " / " + fmt.format(p.donation_points),
        fmt.format(p.river) + " / " + fmt.format(p.river_points),
        fmt.format(p.decks) + " / " + fmt.format(p.deck_points),
        p.war_observed ? fmt.format(p.days_without_decks) + " / " + fmt.format(p.war_observed) : "—", fmt.format(p.award_points)
      );
      const cell = document.createElement("td");
      if (p.podium_decks?.length) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "secondary";
        button.textContent = "Ver mazos";
        button.setAttribute("aria-label", "Ver mazos de " + p.name);
        button.addEventListener("click", () => showDeck(p, p.podium_decks, button));
        cell.append(button);
      } else cell.textContent = "—";
      return row(...values, cell);
    }));
    $("ranking-empty").hidden = ranking.length > 0;

    if (motion.matches || typeof Element.prototype.animate !== "function") return;
    const movements = [...bars.children].map(item => {
      const old = previous.get(item.dataset.player);
      return {item, old, distance: old ? old.top - item.getBoundingClientRect().top : 0};
    });
    for (const {item, old, distance} of movements) {
      if (!old || distance) {
        item.animate(
          [{opacity: old ? 1 : 0, transform: `translateY(${old ? distance : 6}px)`},
            {opacity: 1, transform: "translateY(0)"}],
          {duration: 320, easing: "cubic-bezier(.2,.7,.2,1)"}
        );
      }
      if (!old || old.score !== Number(item.dataset.score)) {
        item.querySelector("progress").animate(
          [{opacity: .25, transform: "scaleX(.15)"}, {opacity: 1, transform: "scaleX(1)"}],
          {duration: 380, easing: "ease-out"}
        );
      }
    }
  }

  async function reload() {
    const current = ++latest;
    const today = new Intl.DateTimeFormat("sv-SE", {timeZone: "America/Montevideo"}).format();
    if (date.value === date.max && date.max !== today) date.value = today;
    date.max = today;
    if (!date.value || !date.validity.valid) return;
    const params = new URLSearchParams({metric: metric, date: date.value});
    const filter = params.toString();
    if (requestedFilter !== filter) {
      requestedFilter = filter;
      rankingFilter = undefined;
      $("ranking-title").textContent = metrics[metric][0];
      for (const header of root.querySelectorAll("[data-activity]")) {
        header.hidden = !metric.startsWith("participacion-");
      }
      $("ranking-note").textContent = "Cargando clasificación…";
      $("ranking-visual").hidden = true;
      $("ranking-rows").replaceChildren();
      $("ranking-empty").hidden = true;
    }
    const [family, period] = metric.split("-");
    if (period) rankingPeriod = period;
    for (const button of families) {
      button.setAttribute("aria-pressed", String(Boolean(period) && button.dataset.rankingFamily === family));
    }
    for (const button of rankingPeriods) {
      button.setAttribute("aria-pressed", String(Boolean(period) && button.dataset.rankingPeriod === period));
    }
    for (const button of classicRankings) {
      button.setAttribute("aria-pressed", String(button.dataset.rankingClassic === metric));
    }
    $("csv").href = root.dataset.export + "?" + params;
    $("history").href = root.dataset.export + "?" + params + "&history=1";
    try {
      const response = await fetch(root.dataset.source + "?" + params);
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (latest !== current) return;
      if (data.oldest) date.min = data.oldest;
      members = data.members;
      $("clan-name").textContent = data.name;
      $("members-total").textContent = data.classic_updated ? fmt.format(data.members_total) : "—";
      $("clan-score").textContent = data.classic_updated ? fmt.format(data.score) : "—";
      $("war-score").textContent = data.classic_updated ? fmt.format(data.war_trophies) : "—";
      $("decks-today").textContent = data.river_updated ? fmt.format(data.decks_today) : "—";
      $("status").textContent = "Plantel: " + stamp(data.classic_updated) + " · Guerra: " + stamp(data.river_updated);
      let note = "Foto del ranking en la fecha elegida.";
      if (metric.startsWith("participacion-")) {
        note = root.dataset.participationNote;
        if (data.participation_updated) note += " Actualización horaria: " + stamp(data.participation_updated) + ".";
      } else if (metric.startsWith("donaciones-")) {
        note = "Cartas donadas y registradas en el período seleccionado.";
      } else if (metric.endsWith("-semanal") || metric.endsWith("-mensual")) {
        const gaps = data.coverage_start && members.some(p => p.gap >= data.coverage_start);
        const pending = members.filter(p => !p.checked || p.checked < Date.now() / 1000 - 600).length;
        note = metric.startsWith("copas-") ? "Solo copas ganadas en partidas de escalera." :
          "Cada duelo, batalla PvP o ataque a barco cuenta como una batalla.";
        if (gaps) note += " Hay partidas que quedaron fuera del registro de Supercell.";
        if (pending) note += " Jugadores pendientes de actualización: " + pending + ".";
      }
      if (metric === "rio" || metric === "mazos" || metric.startsWith("rio-")) {
        note += " Podés consultar hasta cuatro mazos registrados por jugador.";
      }
      $("ranking-note").textContent = note;
      drawRanking(data.ranking, filter);
    } catch {
      if (latest !== current) return;
      $("status").textContent = "No se pudo actualizar. La web volverá a intentarlo.";
      if (rankingFilter !== filter) $("ranking-note").textContent = "No se pudo cargar esta clasificación.";
    }
  }
  let section = $("resumen");
  function showSection() {
    const hash = location.hash.slice(1);
    const allowed = ["resumen", "guerra", ...(root.dataset.rankings === "1" ? ["rankings"] : [])];
    const target = $(allowed.includes(hash) ? hash : "resumen");
    if (section !== target) {
      section.hidden = true;
      target.hidden = false;
      section = target;
      window.scrollTo(0, 0);
    }
    const sectionNames = {resumen:"Resumen", rankings:"Rankings", guerra:"Guerra del río"};
    $("release-section").textContent = sectionNames[section.id];
    for (const link of document.querySelectorAll("[data-rail-item]")) {
      if (link.pathname !== location.pathname) continue;
      if ((link.hash.slice(1) || "resumen") === section.id) {
        link.setAttribute("aria-current", "page");
      } else {
        link.removeAttribute("aria-current");
      }
    }
    if (section.id === "resumen") reloadOverview();
  }

  const chartDate = new Intl.DateTimeFormat("es-UY", {day:"numeric",month:"short",timeZone:"UTC"});
  const metricLabels = {
    copas:"copas ganadas", rio:"batallas del río", participacion:"puntos de participación",
    "donaciones-dia":"donaciones", "mazos-dia":"mazos de guerra", "jugadores-dia":"jugadores activos por día"
  };
  const overviewDay = $("overview-date");
  let appliedDay = overviewDay.value;
  let latestOverview = 0;
  let shownOverview;

  function drawOverview(data, unit) {
    $("trend-total").textContent = fmt.format(data.total);
    $("trend-unit").textContent = unit;
    const days = data.days;
    const max = Math.max(1, ...days.map(item => item.score));
    const min = Math.min(0, ...days.map(item => item.score));
    const points = days.map((item, index) => [
      1000 * (index + .5) / days.length, 134 - 113 * (item.score - min) / (max - min)
    ]);
    const path = points.map(point => point.join(",")).join(" ");
    $("trend-series").setAttribute("points", path);
    $("trend-area").setAttribute("points", points.length
      ? points[0][0] + ",134 " + path + " " + points.at(-1)[0] + ",134" : "");
    const chart = $("trend-line");
    const detail = $("trend-detail");
    const activity = $("trend-detail-link");
    const describe = item => chartDate.format(new Date(item.day + "T12:00:00Z")) + " · " + fmt.format(item.score) + " " + unit;
    chart.querySelectorAll("circle").forEach(point => point.remove());
    let selected = days.length - 1;
    const dots = points.map(([x, y]) => {
      const dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      dot.setAttribute("cx", x);
      dot.setAttribute("cy", y);
      dot.setAttribute("r", 2.4);
      chart.append(dot);
      return dot;
    });
    const buttons = days.map((item, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("aria-label", describe(item));
      if (index === 0 || index === Math.floor(days.length / 2) || index === days.length - 1) {
        const tick = document.createElement("span");
        tick.textContent = chartDate.format(new Date(item.day + "T12:00:00Z"));
        button.append(tick);
      }
      button.addEventListener("pointerenter", () => inspect(index));
      button.addEventListener("pointerleave", () => inspect(selected));
      button.addEventListener("focus", () => inspect(index));
      button.addEventListener("blur", () => inspect(selected));
      button.addEventListener("click", () => select(index));
      return button;
    });
    function inspect(index) {
      dots.forEach((dot, i) => dot.classList.toggle("trend-highlight", i === index));
      detail.textContent = describe(days[index]);
    }
    function select(index) {
      selected = index;
      buttons.forEach((button, i) => button.setAttribute("aria-pressed", String(i === index)));
      activity.href = root.dataset.activity + "?" + new URLSearchParams({fecha:days[index].day});
      inspect(index);
    }
    $("trend-days").replaceChildren(...buttons);
    activity.hidden = !days.length;
    if (days.length) select(selected);
    else detail.textContent = "Todavía no hay datos en este período.";
  }

  async function reloadOverview() {
    if (root.dataset.canActivity !== "1") return;
    const current = ++latestOverview;
    const selected = $("overview-metric").value;
    const key = selected.endsWith("-dia") ? selected : selected + "-semanal";
    const filter = key + ":" + appliedDay;
    const status = $("overview-status");
    if (shownOverview?.key !== filter) {
      status.textContent = "Cargando actividad del clan…";
      status.hidden = false;
      $("overview-charts").hidden = true;
    }
    try {
      const response = await fetch(root.dataset.overview + "?" + new URLSearchParams({metric:key,date:appliedDay,window:"14"}));
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (current !== latestOverview) return;
      const signature = JSON.stringify(data);
      if (shownOverview?.key !== filter || shownOverview.signature !== signature) {
        drawOverview(data, metricLabels[selected]);
        shownOverview = {key:filter, signature};
      }
      status.hidden = true;
      $("overview-charts").hidden = false;
    } catch {
      if (current !== latestOverview) return;
      status.textContent = "No se pudo cargar el resumen. La web volverá a intentarlo.";
      status.hidden = false;
    }
  }

  const dateDialog = $("overview-date-dialog");
  const calendarMonth = new Intl.DateTimeFormat("es-UY", {month:"long", year:"numeric", timeZone:"UTC"});
  const calendarPrevious = $("overview-calendar-prev");
  const calendarNext = $("overview-calendar-next");
  let visibleMonth;
  const monthStart = day => new Date(day.slice(0, 7) + "-01T12:00:00Z");
  const isoDay = day => day.toISOString().slice(0, 10);

  function drawCalendar() {
    const container = $("overview-calendar-days");
    const year = visibleMonth.getUTCFullYear();
    const month = visibleMonth.getUTCMonth();
    const firstColumn = (visibleMonth.getUTCDay() + 6) % 7;
    const length = new Date(Date.UTC(year, month + 1, 0, 12)).getUTCDate();
    $("overview-calendar-month").textContent = calendarMonth.format(visibleMonth);
    calendarPrevious.disabled = visibleMonth <= monthStart(overviewDay.min);
    calendarNext.disabled = visibleMonth >= monthStart(overviewDay.max);
    const days = Array.from({length: firstColumn}, () => document.createElement("span"));
    for (let day = 1; day <= length; day++) {
      const date = new Date(Date.UTC(year, month, day, 12));
      const iso = isoDay(date);
      const button = document.createElement("button");
      button.type = "button";
      button.className = "calendar-day";
      button.textContent = day;
      button.disabled = iso < overviewDay.min || iso > overviewDay.max;
      button.setAttribute("aria-label", chartDate.format(date));
      button.setAttribute("aria-pressed", String(iso === overviewDay.value));
      button.addEventListener("click", () => {
        overviewDay.value = iso;
        dateDialog.close("apply");
      });
      days.push(button);
    }
    container.replaceChildren(...days);
  }
  function moveCalendar(offset) {
    visibleMonth.setUTCMonth(visibleMonth.getUTCMonth() + offset);
    drawCalendar();
  }
  calendarPrevious.addEventListener("click", () => moveCalendar(-1));
  calendarNext.addEventListener("click", () => moveCalendar(1));
  overviewDay.addEventListener("change", () => {
    if (!overviewDay.validity.valid) return;
    visibleMonth = monthStart(overviewDay.value);
    drawCalendar();
  });
  $("open-overview-date").addEventListener("click", () => {
    overviewDay.value = appliedDay;
    visibleMonth = monthStart(appliedDay);
    drawCalendar();
    dateDialog.returnValue = "cancel";
    dateDialog.showModal();
  });
  dateDialog.addEventListener("close", () => {
    if (dateDialog.returnValue !== "apply" || !overviewDay.validity.valid) return;
    appliedDay = overviewDay.value;
    $("overview-date-label").textContent = chartDate.format(new Date(appliedDay + "T12:00:00Z"));
    reloadOverview();
  });
  $("overview-metric").addEventListener("change", reloadOverview);
  $("war-ranking-link")?.addEventListener("click", () => { metric = "rio"; reload(); });
  window.addEventListener("hashchange", showSection);
  showSection();
  setInterval(() => { if (!document.hidden && section.id === "resumen") reloadOverview(); }, 60000);

  const homeRanking = $("home-ranking");
  const homeRankingToggle = $("home-ranking-toggle");
  const homeRankingOptions = $("home-ranking-options");
  homeRankingToggle.addEventListener("click", () => {
    homeRankingOptions.hidden = !homeRankingOptions.hidden;
    homeRankingToggle.setAttribute("aria-expanded", String(!homeRankingOptions.hidden));
    if (!homeRankingOptions.hidden) homeRanking.focus();
  });
  const homeKey = "royale-home-" + root.dataset.profile;
  try {
    const saved = localStorage.getItem(homeKey);
    if ([...homeRanking.options].some(option => option.value === saved)) homeRanking.value = saved;
  } catch {}
  let homeRequest = 0;
  async function reloadHome() {
    if (root.dataset.rankings !== "1") return;
    const [family, period] = homeRanking.value.split("-");
    const labels = {participacion:"Participación", copas:"Evento de copas", rio:"Batallas del río", donaciones:"Donaciones"};
    $("home-ranking-title").textContent = labels[family];
    $("home-ranking-period").textContent = period === "mensual" ? "Este mes" : period ? "Esta semana" : "";
    const id = ++homeRequest;
    try {
      const response = await fetch(root.dataset.source + "?" + new URLSearchParams({metric:homeRanking.value, light:"1"}));
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (id !== homeRequest) return;
      const standings = $("home-standings");
      standings.replaceChildren(...data.ranking.slice(0, 3).map((entry, index) => {
        const line = document.createElement("li");
        const place = document.createElement("span");
        place.className = "mini-place";
        place.textContent = index + 1;
        place.setAttribute("aria-hidden", "true");
        const name = document.createElement("span");
        name.textContent = entry.name;
        const score = document.createElement("strong");
        score.textContent = fmt.format(entry.score);
        line.append(place, name, score);
        return line;
      }));
      $("home-ranking-status").textContent = data.ranking.length ? "" : "Todavía no hay datos para este ranking.";
    } catch {
      if (id === homeRequest) {
        $("home-standings").replaceChildren();
        $("home-ranking-status").textContent = "No se pudo cargar el ranking.";
      }
    }
  }
  homeRanking.addEventListener("change", () => {
    try { localStorage.setItem(homeKey, homeRanking.value); } catch {}
    reloadHome();
  });
  $("home-ranking-link").addEventListener("click", () => { metric = homeRanking.value; reload(); });
  reloadHome();

  for (const button of families) {
    button.addEventListener("click", () => {
      metric = button.dataset.rankingFamily + "-" + rankingPeriod;
      reload();
    });
  }
  for (const button of rankingPeriods) {
    button.addEventListener("click", () => {
      const family = metric.split("-")[0];
      metric = (families.some(option => option.dataset.rankingFamily === family) ? family : "copas")
        + "-" + button.dataset.rankingPeriod;
      reload();
    });
  }
  for (const button of classicRankings) {
    button.addEventListener("click", () => {
      metric = button.dataset.rankingClassic;
      reload();
    });
  }
  date.addEventListener("change", reload);
  reload();
  setInterval(reload, 20000);
}

if ($("wa")) {
  const root = $("wa");
  const form = $("wa-group");
  const selector = form.querySelector("select");
  let groupSignature;
  async function refresh() {
    try {
      const response = await fetch(root.dataset.source);
      if (!response.ok) throw new Error();
      const result = await response.json();
      $("wa-status").textContent = result.state === "qr" ? "QR listo para escanear" : "Estado: " + result.state;
      $("wa-qr").hidden = !result.qr;
      if (result.qr && $("wa-qr").getAttribute("src") !== result.qr) $("wa-qr").src = result.qr;
      if (!result.qr) $("wa-qr").removeAttribute("src");
      form.hidden = result.state !== "conectado" || !result.groups.length;
      const nextSignature = JSON.stringify([result.selected, result.groups]);
      if (nextSignature !== groupSignature) {
        const previous = selector.value;
        selector.replaceChildren(new Option("Elegí un grupo", ""));
        for (const group of result.groups) selector.add(new Option(group.name, group.id));
        selector.value = selector.querySelector('option[value="' + CSS.escape(previous) + '"]') && previous ?
          previous : result.selected || "";
        groupSignature = nextSignature;
      }
    } catch {
      $("wa-status").textContent = "No se pudo consultar WhatsApp. Volviendo a intentar.";
    }
  }
  refresh();
  setInterval(refresh, 5000);
}

if ($("lobby-wa-dialog")) {
  const dialog = $("lobby-wa-dialog");
  const open = $("lobby-wa-open");
  const close = $("lobby-wa-close");
  const image = $("lobby-wa-image");
  const status = $("lobby-wa-status");
  let session;

  function showCode(source) {
    image.hidden = !source;
    if (source && image.getAttribute("src") !== source) image.src = source;
    if (!source) image.removeAttribute("src");
  }

  function endSession() {
    session?.abort();
    session = undefined;
    showCode(null);
  }

  function closeDialog() {
    endSession();
    if (typeof dialog.close === "function") dialog.close();
    else dialog.removeAttribute("open");
    open.focus();
  }
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    endSession();
    open.focus();
  });
  dialog.addEventListener("cancel", event => {
    event.preventDefault();
    closeDialog();
  });
  close.addEventListener("click", closeDialog);

  open.addEventListener("click", async () => {
    if (dialog.open) return;
    const clan = $("lobby-wa-clan").selectedOptions[0];
    $("lobby-wa-name").textContent = clan.textContent.trim();
    $("lobby-wa-config").href = clan.dataset.channels + "#whatsapp";
    status.textContent = "Preparando el código QR…";
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    close.focus();

    const next = new AbortController();
    session = next;
    try {
      const activation = await fetch(clan.dataset.channels, {
        method: "POST",
        headers: {Accept: "application/json"},
        body: new URLSearchParams({csrf: dialog.dataset.csrf, platform: "whatsapp", action: "enable"}),
        signal: next.signal
      });
      if (activation.status !== 204) throw new Error();
    } catch {
      if (!next.signal.aborted) status.textContent = "No se pudo iniciar la vinculación. Cerrá esta ventana y probá de nuevo.";
      return;
    }

    async function refresh() {
      if (next.signal.aborted) return;
      try {
        const response = await fetch(clan.dataset.status, {signal: next.signal});
        if (!response.ok) throw new Error();
        const result = await response.json();
        if (next.signal.aborted) return;
        const qr = result.state === "qr" ? result.qr : null;
        showCode(qr);
        if (result.state === "conectado") {
          status.textContent = result.selected ? "WhatsApp ya está vinculado a un grupo de este clan."
            : "WhatsApp vinculado. Ahora elegí el grupo desde Configurar grupo.";
          return;
        }
        status.textContent = qr ? "QR listo para escanear." : "Esperando el código del bot de WhatsApp…";
      } catch {
        if (next.signal.aborted) return;
        showCode(null);
        status.textContent = "No se pudo consultar el código. Reintentando…";
      }
      setTimeout(refresh, 3000);
    }

    refresh();
  });
}

const deckCopy = $("copy-game-deck");
if (deckCopy && navigator.clipboard?.writeText) {
  deckCopy.hidden = false;
  deckCopy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(deckCopy.dataset.link);
      $("copy-game-deck-status").textContent = "Enlace copiado.";
    } catch {
      $("copy-game-deck-status").textContent = "Mantené presionado el botón de Clash Royale y elegí Copiar enlace.";
    }
  });
}

const discordContinue = $("discord-continue");
if (discordContinue) {
  window.location.replace(discordContinue.href);
}

const reportsForm = $("reports-form");
if (reportsForm) {
  const channel = $("inactive-discord-channel");
  const destinations = [...document.querySelectorAll("[data-report-platform]")];
  const threshold = reportsForm.elements.inactive_days;
  const includeRankings = reportsForm.elements.include_rankings;
  const rankingOptions = reportsForm.querySelector(".report-rankings");

  function updateRankingOptions() {
    rankingOptions.hidden = !includeRankings.checked;
    reportsForm.elements.automatic.disabled = !includeRankings.checked;
    $("report-publish").disabled = !includeRankings.checked;
  }
  includeRankings.addEventListener("change", updateRankingOptions);
  updateRankingOptions();

  function updateInactivityPreview() {
    const discordEnabled = reportsForm.elements.inactive_discord.checked;
    if (channel) {
      channel.hidden = !discordEnabled;
    }
    let hasDestination = false;
    for (const destination of destinations) {
      const control = reportsForm.elements["inactive_" + destination.dataset.reportPlatform];
      destination.hidden = control.disabled || !control.checked;
      hasDestination ||= !destination.hidden;
      for (const days of destination.querySelectorAll("[data-report-days]")) {
        days.textContent = threshold.validity.valid ? threshold.value : "—";
      }
    }
    $("inactivity-preview-empty").hidden = hasDestination;
  }

  reportsForm.addEventListener("input", updateInactivityPreview);
  updateInactivityPreview();
}

const arenaTabs = document.querySelector("[data-arena-tabs]");
if (arenaTabs) {
  const tabs = [...arenaTabs.querySelectorAll("a")];
  const panes = tabs.map(tab => $(tab.hash.slice(1)));
  function selectArenaTab() {
    const active = tabs.findIndex(tab => tab.hash === location.hash);
    const selected = active < 0 ? 0 : active;
    tabs.forEach((tab, index) => {
      if (index === selected) tab.setAttribute("aria-current", "page");
      else tab.removeAttribute("aria-current");
      panes[index].hidden = index !== selected;
    });
  }
  window.addEventListener("hashchange", selectArenaTab);
  selectArenaTab();
}
