"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const make = (name, text) => {
  const node = document.createElement(name);
  if (text !== undefined) node.textContent = text;
  return node;
};

for (const button of $$(".preset")) {
  button.addEventListener("click", () => {
    const { kind, title, event } = button.dataset;
    $("#id_kind").value = kind;
    $("#id_title").value = title;
    $("#id_event_list").value = event;
    $("#id_window").value = title.endsWith("D7") ? "192" : "48";
    $("#id_delay").value = title.endsWith("D7") ? "168" : title.endsWith("D1") ? "24" : "0";
    $("#id_event_list").focus();
  });
}

function readHeader(text, separator) {
  const cols = [];
  let quoted = false;
  let part = "";
  for (let i = 0; i < text.length; i++) {
    const current = text[i];
    if (current === '"') {
      if (quoted && text[i + 1] === '"') {
        part += '"';
        i++;
      } else {
        quoted = !quoted;
      }
    } else if (current === separator && !quoted) {
      cols.push(part);
      part = "";
    } else if (/[\r\n]/.test(current) && !quoted) {
      break;
    } else {
      part += current;
    }
  }
  cols.push(part);
  return cols;
}

const csvFields = {
  assignments: { user_id: "ID пользователя", variant: "Вариант", exposed_at: "Время попадания", device: "Устройство", channel: "Канал" },
  events: { event_id: "ID события", user_id: "ID пользователя", event_name: "Название события", event_at: "Время события", value: "Сумма" },
};
for (const input of $$("[data-csv]")) {
  input.addEventListener("change", async () => {
    const kind = input.dataset.csv;
    const target = document.getElementById(kind + "-map");
    target.replaceChildren();
    target.hidden = true;
    const file = input.files[0];
    if (!file) return;
    const sample = (await file.slice(0, 16384).text()).replace(/^\uFEFF/, "");
    const headers = [",", ";", "\t"].map((char) => readHeader(sample, char)).sort((a, b) => b.length - a.length)[0];
    if (headers.length < 2) return;
    const details = make("details");
    details.append(make("summary", "Сопоставить колонки CSV"));
    for (const [field, title] of Object.entries(csvFields[kind])) {
      const label = make("label", title);
      const select = make("select");
      select.name = kind + "_" + field;
      const automatic = make("option", "Автоматически");
      automatic.value = "";
      select.append(automatic);
      for (const header of headers.slice(0, 120)) {
        const option = make("option", header);
        option.value = header;
        select.append(option);
      }
      label.append(select);
      details.append(label);
    }
    target.append(details);
    target.hidden = false;
  });
}

const raw = $("#trend-payload");
if (raw) {
  const { data, groups, binary } = JSON.parse(raw.textContent);
  const control = groups.find((item) => item.control).code;
  const { labels, series } = data;
  const chartNames = { cumulative: "Метрика накопительно", daily: "Метрика по дням", traffic: "Набор участников", effect: "Абсолютный эффект" };
  const chooser = $("#chart-date");
  const legend = $("#chart-legend");
  const holder = $("#trend");
  const detail = $("#chart-detail");
  const number = new Intl.NumberFormat("ru", { maximumFractionDigits: 2 });
  const dashes = ["", "8 4", "3 4", "10 4 2 4"];
  const active = { mode: "cumulative", point: labels.length - 1 };
  const svgEl = (tag, attrs = {}, value) => {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, val] of Object.entries(attrs)) el.setAttribute(key, val);
    if (value !== undefined) el.textContent = value;
    return el;
  };
  const x = (n) => 70 + (labels.length > 1 ? 725 * n / (labels.length - 1) : 360);
  const unit = () => active.mode === "effect" && binary ? " п.п." : binary && active.mode !== "traffic" ? "%" : "";
  const display = (p) => p == null ? "—" : number.format(p * (unit() ? 100 : 1)) + unit();
  const shown = () => groups.filter((g) => active.mode !== "effect" || g.code !== control);
  const updateIndex = (i) => {
    active.point = i;
    chooser.value = i;
    const text = shown().map((g) => {
      const a = series[g.code];
      const estimate = display(a[active.mode][i]);
      const bounds = active.mode === "effect" && a.low[i] != null ? " [" + display(a.low[i]) + "; " + display(a.high[i]) + "]" : "";
      return g.code + ": " + estimate + bounds;
    });
    detail.textContent = labels[i] + " · " + text.join(" · ");
    const cursor = $("#chart-cursor");
    if (cursor) {
      cursor.setAttribute("x1", x(i));
      cursor.setAttribute("x2", x(i));
    }
  };
  function renderChart() {
    holder.replaceChildren();
    legend.replaceChildren();
    const mode = active.mode;
    const visible = shown();
    const values = visible.flatMap(({ code }) => mode === "effect" ? [...series[code].effect, ...series[code].low, ...series[code].high] : series[code][mode]).filter((n) => n != null);
    if (!values.length) {
      holder.append(make("p", "Для этого графика пока нет наблюдений."));
      updateIndex(active.point);
      return;
    }
    const min = mode === "effect" ? Math.min(...values, 0) : Math.min(...values);
    const max = mode === "effect" ? Math.max(...values, 0) : Math.max(...values);
    const range = max - min || Math.max(Math.abs(min) * 0.1, binary && mode !== "traffic" ? .02 : 1);
    const bottom = min - range * .12;
    const top = max + range * .12;
    const y = (v) => 230 - 204 * (v - bottom) / (top - bottom);
    const svg = svgEl("svg", { viewBox: "0 0 820 262", role: "img", "aria-label": chartNames[mode] });
    for (let i = 0; i <= 4; i++) {
      const value = min + (max - min) * i / 4;
      if (i > 0 && min === max) continue;
      svg.append(svgEl("line", { x1: 70, x2: 795, y1: y(value), y2: y(value), stroke: "#DFE5ED" }),
        svgEl("text", { x: 63, y: y(value) + 4, "text-anchor": "end", fill: "#62758B", "font-size": 11 }, display(value)));
    }
    if (mode === "effect") {
      svg.append(svgEl("line", { x1: 70, x2: 795, y1: y(0), y2: y(0), stroke: "#687E97", "stroke-dasharray": "4 4" }));
    }
    const ticks = new Set([0, labels.length - 1]);
    for (let i = 0; i < labels.length - 1; i += Math.ceil(labels.length / 7)) ticks.add(i);
    for (const i of ticks) {
      svg.append(svgEl("text", { x: x(i), y: 249, "text-anchor": "middle", fill: "#62758B", "font-size": 11 }, labels[i]));
    }
    for (const g of visible) {
      const i = groups.indexOf(g);
      const item = series[g.code];
      if (mode === "effect") {
        let span = [];
        const flush = () => {
          if (span.length >= 2) {
            const high = span.map((j) => [x(j), y(item.high[j])]);
            const low = [...span].reverse().map((j) => [x(j), y(item.low[j])]);
            svg.append(svgEl("polygon", { points: [...high, ...low].map((p) => p.join(",")).join(" "), fill: g.color, opacity: ".16" }));
          }
          span = [];
        };
        item.low.forEach((v, j) => { if (v == null) flush(); else span.push(j); });
        flush();
      }
      let path = "";
      let gap = true;
      item[mode].forEach((value, j) => {
        if (value == null) {
          gap = true;
        } else {
          path += (gap ? "M " : " L ") + x(j) + " " + y(value);
          if (labels.length === 1 || mode === "daily" || gap) {
            svg.append(svgEl("circle", { cx: x(j), cy: y(value), r: 3, fill: g.color }));
          }
          gap = false;
        }
      });
      svg.append(svgEl("path", { d: path, fill: "none", stroke: g.color, "stroke-width": 2.8, "stroke-dasharray": dashes[i] }));
      const key = make("span");
      key.className = "series-key";
      const dot = make("i");
      dot.style.setProperty("--series", g.color);
      key.append(dot, g.code + (g.control ? " · контроль" : ""));
      legend.append(key);
    }
    svg.append(svgEl("line", { id: "chart-cursor", x1: x(active.point), x2: x(active.point), y1: 26, y2: 230, stroke: "#62758B", "stroke-dasharray": "3 3" }));
    holder.append(svg);
    svg.addEventListener("pointermove", (event) => {
      const point = svg.createSVGPoint();
      point.x = event.clientX;
      point.y = event.clientY;
      const at = point.matrixTransform(svg.getScreenCTM().inverse());
      updateIndex(Math.max(0, Math.min(labels.length - 1, Math.round((at.x - 70) / 725 * (labels.length - 1)))));
    });
    updateIndex(active.point);
  }
  labels.forEach((label, index) => {
    const option = make("option", label);
    option.value = index;
    chooser.append(option);
  });
  chooser.addEventListener("change", () => updateIndex(Number(chooser.value)));
  for (const button of $$("[data-chart]")) {
    button.addEventListener("click", () => {
      active.mode = button.dataset.chart;
      for (const sibling of $$("[data-chart]")) sibling.setAttribute("aria-pressed", sibling === button ? "true" : "false");
      renderChart();
    });
  }
  renderChart();
}

const groupSpec = $("#id_variant_spec");
const groupEditor = $("#group-editor");
if (groupSpec && groupEditor && !groupSpec.disabled) {
  const values = groupSpec.value.split(",").map((part) => part.trim().split(":"));
  if (values.every((part) => part.length === 2)) {
    const field = groupSpec.closest(".field");
    const slot = make("div");
    slot.className = "group-editor";
    const title = make("div", "Варианты и доли трафика");
    title.className = "label";
    const rows = make("div");
    const total = make("small");
    total.setAttribute("role", "status");
    const add = make("button", "Добавить вариант");
    add.type = "button";
    add.className = "button small";
    const sync = () => {
      const current = $$(".group-editor-row", rows);
      const n = current.reduce((sum, row) => sum + Number($(".share", row).value), 0);
      groupSpec.value = current.map((row) => $(".variant-name", row).value.trim() + ":" + $(".share", row).value).join(", ");
      add.disabled = current.length >= 4;
      for (const row of current) $(".remove", row).disabled = current.length <= 2;
      total.textContent = "Сумма долей: " + n + "% из 100%";
    };
    function row(name, value) {
      const outer = make("div");
      outer.className = "group-editor-row";
      const label = make("input");
      label.value = name;
      label.className = "variant-name";
      label.maxLength = 30;
      label.setAttribute("aria-label", "Имя варианта");
      label.required = true;
      const weight = make("input");
      weight.type = "number";
      weight.min = "1";
      weight.max = "99";
      weight.value = value;
      weight.required = true;
      weight.className = "share";
      weight.setAttribute("aria-label", "Доля трафика, проценты");
      const remove = make("button", "Убрать");
      remove.type = "button";
      remove.className = "button small remove";
      remove.addEventListener("click", () => { outer.remove(); sync(); });
      outer.append(label, weight, remove);
      outer.addEventListener("input", sync);
      rows.append(outer);
    }
    for (const [name, weight] of values) row(name, weight);
    add.addEventListener("click", () => {
      const names = $$(".variant-name", rows).map((input) => input.value);
      row(["A", "B", "C", "D"].find((name) => !names.includes(name)) || "", "");
      sync();
    });
    slot.append(title, rows, add, total);
    field.before(slot);
    field.querySelector("label").hidden = true;
    const hint = $(".helptext", field);
    if (hint) hint.hidden = true;
    groupSpec.type = "hidden";
    sync();
  }
}
