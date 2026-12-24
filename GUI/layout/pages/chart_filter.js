/* Filter icon in the toolbar of the restraint and compare charts.
 *
 * A click filters every line of a time chart with SAE J211-1 CFC 60, another click
 * shows the output again. Only the drawing changes: the stored results, the peak
 * values and the injury criteria stay as they are. The title says when a chart is
 * filtered, so a saved picture does too.
 */
(function () {
    "use strict";
    var CFC = 60;
    // SAE J211-1 sec. 9.2: at least 10 samples per CFC hertz (as SAMPLES_PER_CFC_HZ
    // in reference_values.py)
    var MAX_STEP_MS = 1000 / (10 * CFC);
    var SUFFIX = " (filtered, CFC " + CFC + ")";
    var ICON = "M3 4h18l-7 9v6l-4 2v-8z";

    /* Same filter as cfc_filter in neck_loads.py (coefficients of Dynasaur's
     * calc/cfc.py, both ends padded with the point-mirrored 10 ms). */
    function cfcFilter(v, dt) {
        var n = v.length;
        if (n < 4 || !(dt > 0)) { return v; }
        var wa = Math.tan(2 * Math.PI * CFC * 2.0775 * dt * 1e-3 / 2);
        var den = 1 + Math.SQRT2 * wa + wa * wa;
        var a0 = wa * wa / den, a1 = 2 * a0;
        var b1 = -2 * (wa * wa - 1) / den;
        var b2 = (-1 + Math.SQRT2 * wa - wa * wa) / den;
        var pad = Math.max(1, Math.min(n - 1, Math.round(10 / dt)));
        var x = [], i;
        for (i = pad; i >= 1; i--) { x.push(2 * v[0] - v[i]); }
        for (i = 0; i < n; i++) { x.push(v[i]); }
        for (i = n - 2; i >= n - 1 - pad; i--) { x.push(2 * v[n - 1] - v[i]); }
        function run(s) {
            var y = [s[0], s[1]];
            for (var k = 2; k < s.length; k++) {
                y.push(a0 * s[k] + a1 * s[k - 1] + a0 * s[k - 2] + b1 * y[k - 1] + b2 * y[k - 2]);
            }
            return y;
        }
        return run(run(x).reverse()).reverse().slice(pad, pad + n);
    }

    /* Sampling step [ms]; NaN when x does not only grow. Signals that were saved less
     * often than others end in empty rows, these are skipped. */
    function step(x) {
        var d = [];
        for (var i = 1; i < x.length && d.length < 2000; i++) {
            if (x[i] !== null && x[i - 1] !== null && isFinite(x[i] - x[i - 1])) {
                if (x[i] < x[i - 1]) { return NaN; }
                d.push(x[i] - x[i - 1]);
            }
        }
        d.sort(function (p, q) { return p - q; });
        return d.length ? d[d.length >> 1] : NaN;
    }

    /* Filtered values of a line; gaps stay gaps. */
    function filtered(trace) {
        var dt = step(trace.x), out = Array.from(trace.y, function (value) {
            return value === null || !isFinite(value) ? null : Number(value);
        });
        if (!(dt > 0 && dt <= MAX_STEP_MS)) { return out; }
        for (var i = 0; i < out.length;) {
            if (out[i] === null) { i++; continue; }
            var j = i;
            while (j < out.length && out[j] !== null) { j++; }
            var part = cfcFilter(out.slice(i, j), dt);
            for (var k = i; k < j; k++) { out[k] = part[k - i]; }
            i = j;
        }
        return out;
    }

    function isTimeChart(gd) {
        return Object.keys(gd._fullLayout).some(function (key) {
            var axis = gd._fullLayout[key];
            return /^xaxis\d*$/.test(key) && axis.title && /^time\b/i.test(axis.title.text || "");
        });
    }

    /* Indices of the lines that can be filtered. */
    function lines(gd) {
        if (!isTimeChart(gd)) { return []; }
        return gd._fullData.filter(function (t) {
            if (!/^scatter(gl)?$/.test(t.type) || !/lines/.test(t.mode || "") ||
                    t.stackgroup || !t.x || !t.y || t.y.length < 10) { return false; }
            var dt = step(t.x);
            return dt > 0 && dt <= MAX_STEP_MS;
        }).map(function (t) { return t.index; });
    }

    function titleOf(gd) {
        return ((gd.layout.title && gd.layout.title.text) || "").replace(SUFFIX, "");
    }

    function show(gd) {
        var state = gd._hiveFilter, indices = lines(gd);
        state.raw = indices.map(function (i) { return gd.data[i].y; });
        state.indices = indices;
        state.shown = indices.map(function (i) {
            return filtered(gd._fullData.filter(function (t) { return t.index === i; })[0]);
        });
        return window.Plotly.update(gd, {y: state.shown},
                                    {"title.text": titleOf(gd) + SUFFIX}, indices);
    }

    function restore(gd) {
        var state = gd._hiveFilter;
        return window.Plotly.update(gd, {y: state.raw}, {"title.text": titleOf(gd)},
                                    state.indices);
    }

    function isShown(gd) {
        var state = gd._hiveFilter;
        return state.indices && state.indices.every(function (i, k) {
            return gd.data[i] && gd.data[i].y === state.shown[k];
        });
    }

    function mark(gd) {
        var button = gd.querySelector(".hive-filter-btn");
        if (!button) { return; }
        var on = gd._hiveFilter.on;
        button.classList.toggle("active", on);
        // Plotly colours its own icons this way, too
        var colors = gd._fullLayout.modebar;
        button.querySelector("path").style.fill = on ? colors.activecolor : colors.color;
        button.setAttribute("data-title", on ? "Show the unfiltered output"
            : "Filter out noise (CFC " + CFC + ")");
    }

    function toggle(gd) {
        var state = gd._hiveFilter;
        state.on = !state.on;
        if (state.on) { show(gd); } else if (isShown(gd)) { restore(gd); }
        mark(gd);
    }

    function addButton(gd) {
        var options = (gd._context && gd._context.toImageButtonOptions) || {};
        // only the charts made with restraint_style.graph_config
        if (!/^hive_/.test(options.filename || "") || !gd._fullLayout || !gd._fullData) { return; }
        var group = gd.querySelector(".modebar-group"), old = gd.querySelector(".hive-filter-btn");
        if (!group) { return; }
        if (!gd._hiveFilter) {
            gd._hiveFilter = {on: false};
            gd.on("plotly_afterplot", function () {
                // a new figure from the server comes unfiltered: filter it as well
                if (gd._hiveFilter.on && !isShown(gd) && lines(gd).length) { show(gd); }
                schedule();
            });
        }
        var wanted = lines(gd).length > 0;
        if (old && !wanted) { old.remove(); }
        if (old || !wanted) { return; }
        var button = document.createElement("button");
        button.type = "button";
        button.className = "modebar-btn hive-filter-btn";
        button.setAttribute("rel", "tooltip");
        button.setAttribute("data-toggle", "false");
        button.innerHTML = '<svg viewBox="0 0 24 24" class="icon" height="1em" width="1em">' +
            '<path d="' + ICON + '"></path></svg>';
        button.addEventListener("click", function () { toggle(gd); });
        group.insertBefore(button, group.firstChild);
        mark(gd);
    }

    var waiting = false;
    function schedule() {
        if (waiting) { return; }
        waiting = true;
        setTimeout(function () {
            waiting = false;
            document.querySelectorAll(".js-plotly-plot").forEach(addButton);
        }, 100);
    }

    new MutationObserver(function (changes) {
        // toolbars are rebuilt with the charts; hovering a chart is ignored
        if (changes.some(function (change) {
            return Array.prototype.some.call(change.addedNodes, function (node) {
                return node.nodeType === 1 && node.namespaceURI.indexOf("svg") < 0 &&
                    !node.classList.contains("hive-filter-btn");
            });
        })) { schedule(); }
    }).observe(document.documentElement, {childList: true, subtree: true});

    window.hiveChartFilter = {cfcFilter: cfcFilter};
}());
