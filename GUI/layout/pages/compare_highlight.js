/* Compare page: pointing at a simulation's name fades the others in the table and in
 * the charts, a click on the name hides or shows the simulation.
 *
 * Table cells carry the simulation as data-sim, chart lines as legendgroup. Only
 * opacity and visibility change, so the filter icon (chart_filter.js) works as usual.
 * The state is kept here and applied again to every new chart.
 *
 * Also here: the pages of the table, and 'Play together' of the occupant motion.
 */
(function () {
    "use strict";
    var FADED = 0.12;
    var hidden = {}, pointed = null;

    var css = document.createElement("style");
    css.textContent = [
        ".cmp-table{width:100%;border-collapse:separate;border-spacing:0;table-layout:fixed;font-size:.92rem}",
        ".cmp-table td,.cmp-table th{padding:.28rem .6rem;vertical-align:middle;overflow-wrap:break-word}",
        ".cmp-table thead th{position:sticky;top:0;z-index:5;background:#fff;border-bottom:2px solid #dee2e6}",
        ".cmp-table .cmp-label{width:27%}",
        ".cmp-table tbody tr>td{border-bottom:1px solid #f0f2f4}",
        ".cmp-tabs{display:flex;flex-wrap:wrap;gap:0 .2rem;border-bottom:1px solid #dee2e6;margin:0 30px .4rem 0}",
        ".cmp-tab{border:0;background:none;padding:.45rem .8rem;color:#5f6b76;border-bottom:3px solid transparent}",
        ".cmp-tab:hover{color:#111}",
        ".cmp-cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(290px,1fr));gap:.9rem;padding-top:.5rem}",
        ".cmp-card{background:#fff;border:1px solid #e3e7ea;border-radius:10px;padding:.6rem .9rem .8rem;cursor:pointer}",
        ".cmp-card:hover{border-color:#8d99a3}",
        ".cmp-card.cmp-empty{cursor:default;border:1px dashed #cfd6db}",
        ".cmp-region{border:0;background:none;padding:0;font-weight:600;font-size:1rem}",
        ".cmp-mini:empty{display:none}",
        ".cmp-value{margin-top:.5rem}",
        ".cmp-bar{display:flex;align-items:center;gap:.5rem}",
        ".cmp-track{position:relative;flex:1;height:9px}",
        ".cmp-fill{position:absolute;left:0;top:0;height:100%;min-width:1px;border-radius:0 4px 4px 0}",
        ".cmp-limit{position:absolute;top:-5px;bottom:-5px;border-left:2px dashed #5f6b76}",
        ".cmp-limit-key{display:inline-block;height:1em;border-left:2px dashed #5f6b76;margin:0 .5em -.15em 0}",
        ".cmp-number{width:6em;text-align:right;color:#5f6b76}",
        ".cmp-checks{display:flex;flex-wrap:wrap;gap:.1rem 1rem}",
        ".cmp-sim{transition:opacity .12s}",
        ".cmp-clock{flex:1 1 240px;max-width:520px;accent-color:#0173b2}",
        ".cmp-time{min-width:5em}",
        ".cmp-arrow{margin-left:.4em;color:#5f6b76}",
        ".cmp-table tbody tr{display:none}",
        ".cmp-mark{display:inline-block;width:1.3em;text-align:center;font-weight:700}",
        ".cmp-swatch{display:inline-block;width:.8em;height:.8em;border-radius:3px;margin-right:.45em}",
        ".cmp-table th .cmp-name{display:flex;justify-content:flex-end;align-items:flex-start}",
        ".cmp-chip,.cmp-star{border:0;background:none;padding:0;font-weight:600;text-align:right}",
        ".cmp-star{margin-left:.35em;color:#5f6b76}",
        "button.cmp-star:hover{color:#111}",
        "td[data-sim],th[data-sim]>*{transition:opacity .12s}",
        ".cmp-wrap{padding-right:30px}",          // beside the animation tab of the window
        ".cmp-charts{min-height:490px;transition:opacity .12s .15s}",
        '.cmp-charts:empty::before{content:"Loading the chart…";color:#5f6b76;font-size:.9rem}',
        ".cmp-charts[data-dash-is-loading]{opacity:.5}",
        // the app's loading screen would blank the table for every chart
        "#compare-root{visibility:visible}",
        "div:has(>div>#_pages_content>#compare-root)>div:has(>.dash-spinner-container)" +
            "{display:none!important}",
        "@media (max-width:900px){.cmp-wrap{overflow-x:auto}}"
    ].join("\n");
    var state = document.createElement("style");
    document.head.appendChild(css);
    document.head.appendChild(state);

    var OVERVIEW = "Overview", shownPage = null;

    /* Every page shows only its own rows of the table. */
    function showPage() {
        var root = document.getElementById("compare-root");
        var match = root && /cmp-open-(\S+)/.exec(root.className || "");
        var page = match ? match[1] : OVERVIEW;
        var tabs = document.querySelector(".cmp-tabs");
        // the chosen simulations may not have this page, e.g. no airbags
        if (!tabs || !tabs.querySelector('[data-page="' + page + '"]')) { page = OVERVIEW; }
        if (tabs && page !== shownPage) {
            shownPage = page;
            if (tabs.getBoundingClientRect().top < 0) {
                setTimeout(function () { tabs.scrollIntoView(); }, 0);
            }
        }
        return '[data-page="' + page + '"]{color:#111;font-weight:600;border-bottom-color:#0173b2}' +
            ".cmp-table tbody tr.cmp-of-" + page + "{display:table-row}";
    }

    /* Table: rules instead of classes, they survive a new table. */
    function styleTable() {
        var rules = Object.keys(hidden).map(function (id) {
            return 'td[data-sim="' + id + '"],.cmp-sim[data-sim="' + id + '"],' +
                'th[data-sim="' + id + '"]>*{opacity:.3}' +
                '[data-chip="' + id + '"]{text-decoration:line-through}';
        });
        if (pointed && !hidden[pointed]) {
            // the header itself stays opaque: the table scrolls under it
            rules.push('td[data-sim]:not([data-sim="' + pointed + '"]),' +
                '.cmp-sim:not([data-sim="' + pointed + '"]),' +
                'th[data-sim]:not([data-sim="' + pointed + '"])>*{opacity:.35}');
        }
        var text = showPage() + rules.join("");
        if (state.textContent !== text) { state.textContent = text; }
    }

    function styleChart(gd) {
        if (!gd.data || !gd._fullLayout || !window.Plotly) { return; }
        var update = {visible: [], opacity: []}, indices = [];
        gd.data.forEach(function (trace, index) {
            var id = trace.legendgroup;
            if (!id || !document.querySelector('[data-chip="' + id + '"]')) { return; }
            var visible = !hidden[id];
            var opacity = pointed && !hidden[pointed] && pointed !== id ? FADED : 1;
            if ((trace.visible !== false) === visible &&
                    (trace.opacity === undefined ? 1 : trace.opacity) === opacity) { return; }
            indices.push(index);
            update.visible.push(visible);
            update.opacity.push(opacity);
        });
        if (indices.length) { window.Plotly.restyle(gd, update, indices); }
    }

    var waiting = null;
    function apply(delay) {
        styleTable();
        clearTimeout(waiting);
        waiting = setTimeout(function () {
            document.querySelectorAll("#compare-root .js-plotly-plot").forEach(styleChart);
        }, delay);
    }

    function chipOf(event) {
        return event.target.closest ? event.target.closest("[data-chip]") : null;
    }

    document.addEventListener("mouseover", function (event) {
        var chip = chipOf(event), id = chip ? chip.getAttribute("data-chip") : null;
        var bar = event.target.closest && event.target.closest(".cmp-bar");
        if (bar) { id = bar.getAttribute("data-sim"); }
        if (id !== pointed) { pointed = id; apply(80); }
    });
    document.addEventListener("click", function (event) {
        var chip = chipOf(event);
        if (!chip) { return; }
        var id = chip.getAttribute("data-chip");
        if (hidden[id]) { delete hidden[id]; } else { hidden[id] = true; }
        apply(0);
    });

    /* --- Occupant motion: both views on one clock --- */
    var PLAY = "▶ Play together", PAUSE = "❚❚ Pause", PLAY_MS = 8000, timer = null;

    function frameTimes(gd) {
        return ((gd._transitionData && gd._transitionData._frames) || []).map(function (f) {
            return f.name;
        });
    }

    /* Every view shows its frame nearest to the clock (a run that has ended, its last).
     * Resolves when the frames are drawn. */
    function showTime(clock) {
        var drawn = [];
        document.querySelectorAll(".cmp-motion").forEach(function (box) {
            var gd = box.querySelector(".js-plotly-plot");
            if (!gd || !window.Plotly) { return; }
            var time = clock - Number(box.getAttribute("data-shift") || 0);
            var name = frameTimes(gd).reduce(function (best, n) {
                return best === null || Math.abs(n - time) < Math.abs(best - time) ? n : best;
            }, null);
            if (name === null || gd._hiveFrame === name) { return; }
            gd._hiveFrame = name;
            drawn.push(window.Plotly.animate(gd, [name], {
                mode: "immediate", transition: {duration: 0}, frame: {duration: 0, redraw: true}
            }).catch(function () { /* replaced by the next frame */ }));
        });
        var label = document.querySelector(".cmp-time");
        if (label) { label.textContent = Math.round(clock) + " ms"; }
        return Promise.all(drawn);
    }

    function pause() {
        clearInterval(timer);
        timer = null;
        var button = document.querySelector(".cmp-play");
        if (button) { button.textContent = PLAY; }
    }

    function play(button) {
        var slider = document.querySelector(".cmp-clock");
        var first = Number(slider.min), last = Number(slider.max);
        var from = Number(slider.value) >= last ? first : Number(slider.value);
        var started = performance.now(), drawing = false;
        button.textContent = PAUSE;
        timer = setInterval(function () {
            if (!slider.isConnected) { pause(); return; }    // another page or run
            if (drawing) { return; }        // a slow computer skips frames, the time stays right
            var clock = Math.min(last, from + (performance.now() - started) *
                (last - first) / PLAY_MS);
            slider.value = clock;
            drawing = true;
            showTime(clock).then(function () { drawing = false; });
            if (clock >= last) { pause(); }
        }, 50);
    }

    document.addEventListener("click", function (event) {
        var button = event.target.closest && event.target.closest(".cmp-play");
        if (!button) { return; }
        if (timer) { pause(); } else {
            document.querySelectorAll(".cmp-motion .js-plotly-plot").forEach(function (gd) {
                gd._hiveFrame = null;       // it may have been played on its own
            });
            play(button);
        }
    });
    document.addEventListener("input", function (event) {
        if (event.target.classList && event.target.classList.contains("cmp-clock")) {
            pause();
            showTime(Number(event.target.value));
        }
    });
    // a view's own buttons and slider take over
    document.addEventListener("mousedown", function (event) {
        var box = event.target.closest && event.target.closest(".cmp-motion");
        if (box) {
            if (timer) { pause(); }
            var gd = box.querySelector(".js-plotly-plot");
            if (gd) { gd._hiveFrame = null; }
        }
    }, true);

    new MutationObserver(function () {
        if (document.getElementById("compare-root")) { apply(120); }
    }).observe(document.documentElement, {childList: true, subtree: true,
                                          attributes: true, attributeFilter: ["class"]});
}());
