// Monitoring charts, drawn as SVG from the JSON the server embeds in the page.
// Specs follow the data-viz rules: single series in the brand series colour, thin columns (max 24px)
// with 4px rounded tops, a 2px line with 8px markers, hairline gridlines, sparse axis labels,
// and a tooltip on hover and keyboard focus. Every value is also in the "Show as table" view.
(function () {
  const source = document.getElementById("chart-data");
  if (!source) return;
  const data = JSON.parse(source.textContent);
  const SVG = "http://www.w3.org/2000/svg";
  const HEIGHT = 220;
  const MARGIN = { top: 14, right: 12, bottom: 28, left: 40 };

  const tooltip = document.createElement("div");
  tooltip.className = "chart-tooltip";
  tooltip.hidden = true;
  tooltip.setAttribute("role", "status");
  document.body.append(tooltip);

  function node(name, attributes, parent) {
    const element = document.createElementNS(SVG, name);
    for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
    parent.append(element);
    return element;
  }

  // A clean axis: 4 steps of 1, 2, 2.5, or 5 times a power of ten.
  function scale(maxValue) {
    const rough = Math.max(maxValue, 1) / 4;
    const power = 10 ** Math.floor(Math.log10(rough));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= rough);
    return { step, max: step * 4 };
  }

  function showTip(anchor, value, label) {
    tooltip.replaceChildren();
    const strong = document.createElement("strong");
    strong.textContent = value;  // textContent, never innerHTML
    const small = document.createElement("span");
    small.textContent = label;
    tooltip.append(strong, small);
    tooltip.hidden = false;
    const box = anchor.getBoundingClientRect();
    const left = Math.min(window.innerWidth - tooltip.offsetWidth - 8, Math.max(8, box.left + box.width / 2 - tooltip.offsetWidth / 2));
    tooltip.style.left = `${left + window.scrollX}px`;
    tooltip.style.top = `${box.top + window.scrollY - tooltip.offsetHeight - 8}px`;
  }

  function hideTip() {
    tooltip.hidden = true;
  }

  function draw(container, entering = false) {
    const kind = container.dataset.chart;
    const rows = data.timeline;
    const values = rows.map((row) => (kind === "columns" ? row.critiques : row.median_s));
    const width = Math.max(container.clientWidth, 280);
    const plotW = width - MARGIN.left - MARGIN.right;
    const plotH = HEIGHT - MARGIN.top - MARGIN.bottom;
    const { step, max } = scale(Math.max(0, ...values.filter((v) => v !== null)));
    const band = plotW / rows.length;
    const x = (i) => MARGIN.left + band * i + band / 2;
    const y = (v) => MARGIN.top + plotH - (v / max) * plotH;

    container.replaceChildren();
    const svg = node("svg", { viewBox: `0 0 ${width} ${HEIGHT}`, width, height: HEIGHT }, container);
    if (entering) svg.classList.add("is-entering");  // the first drawing grows in (effects.css)

    // Gridlines and y-axis labels (recessive hairlines).
    for (let v = 0; v <= max + step / 2; v += step) {
      node("line", { x1: MARGIN.left, x2: width - MARGIN.right, y1: y(v), y2: y(v), class: v === 0 ? "baseline" : "gridline" }, svg);
      const text = node("text", { x: MARGIN.left - 8, y: y(v) + 4, class: "axis-text", "text-anchor": "end" }, svg);
      text.textContent = Number.isInteger(v) ? v : v.toFixed(1);
    }
    // X labels: as many as fit without colliding.
    const every = Math.ceil(rows.length / Math.max(1, Math.floor(plotW / 56)));
    rows.forEach((row, i) => {
      if (i % every !== 0) return;
      const text = node("text", { x: x(i), y: HEIGHT - 8, class: "axis-text", "text-anchor": "middle" }, svg);
      text.textContent = row.label;
    });

    const marks = node("g", {}, svg);
    if (kind === "columns") {
      const barW = Math.min(24, band * 0.6);
      rows.forEach((row, i) => {
        const h = y(0) - y(row.critiques);
        if (h <= 0) return;
        const left = x(i) - barW / 2, top = y(row.critiques), r = Math.min(4, barW / 2, h);
        // Rounded data-end on top, square at the baseline.
        node("path", {
          class: "bar", "data-index": i, style: `--i: ${i}`,
          d: `M${left},${y(0)} V${top + r} Q${left},${top} ${left + r},${top} H${left + barW - r} Q${left + barW},${top} ${left + barW},${top + r} V${y(0)} Z`,
        }, marks);
      });
    } else {
      let path = "", open = false;
      rows.forEach((row, i) => {
        if (row.median_s === null) { open = false; return; }
        path += `${open ? "L" : "M"}${x(i)},${y(row.median_s)} `;
        open = true;
      });
      // pathLength="1" lets the CSS draw the line from start to end with one dash.
      if (path) node("path", { class: "line", d: path, pathLength: 1 }, marks);
      rows.forEach((row, i) => {
        if (row.median_s !== null) node("circle", { class: "dot", cx: x(i), cy: y(row.median_s), r: 4 }, marks);
      });
    }

    // Hit targets: the whole band of each bucket, larger than the mark, focusable for keyboards.
    const crosshair = node("line", { class: "crosshair", y1: MARGIN.top, y2: y(0), x1: 0, x2: 0, visibility: "hidden" }, svg);
    rows.forEach((row, i) => {
      const value = kind === "columns"
        ? `${row.critiques} critique${row.critiques === 1 ? "" : "s"}${row.failed ? ` (${row.failed} failed)` : ""}`
        : (row.median_s === null ? "No finished critiques" : `${row.median_s} s median`);
      const hit = node("rect", {
        class: "hit", x: MARGIN.left + band * i, y: MARGIN.top, width: band, height: plotH,
        tabindex: 0, "aria-label": `${row.label}: ${value}`,
      }, svg);
      const enter = () => {
        if (kind === "line") {
          crosshair.setAttribute("x1", x(i)); crosshair.setAttribute("x2", x(i));
          crosshair.setAttribute("visibility", "visible");
        }
        marks.querySelector(`[data-index="${i}"]`)?.classList.add("is-active");
        showTip(hit, value, row.label);
      };
      const leave = () => {
        crosshair.setAttribute("visibility", "hidden");
        marks.querySelector(`[data-index="${i}"]`)?.classList.remove("is-active");
        hideTip();
      };
      hit.addEventListener("pointerenter", enter);
      hit.addEventListener("pointerleave", leave);
      hit.addEventListener("focus", enter);
      hit.addEventListener("blur", leave);
    });
  }

  const charts = document.querySelectorAll("[data-chart]");
  charts.forEach((chart) => draw(chart, true));
  // Redraw when the width really changes. The observer also reports once on start, which is skipped
  // so it doesn't cut the opening animation short.
  const grid = document.querySelector(".chart-grid");
  let width = grid.clientWidth;
  let pending = null;
  new ResizeObserver(() => {
    if (grid.clientWidth === width) return;
    width = grid.clientWidth;
    cancelAnimationFrame(pending);
    pending = requestAnimationFrame(() => charts.forEach((chart) => draw(chart)));
  }).observe(grid);
})();
