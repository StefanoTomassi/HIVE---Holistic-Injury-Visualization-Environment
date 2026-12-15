/* Workspace page: search, pages and opened rows of the table of simulations, all in
 * the browser (project_table.py). Rows are hidden, never removed, so the compare
 * ticks of simulations on other pages or outside the search stay.
 *
 * A simulation matches when its name holds every typed word, ignoring case
 * ("crash dv50"). A new search or page size goes back to page 1.
 */
function (query, size, page, _clicks, _view, open, rowIds) {
    var ctx = window.dash_clientside.callback_context;
    var fired = (ctx.triggered || []).map(function (t) { return t.prop_id; });
    var restart = fired.some(function (p) {
        return p.indexOf("project-search.") === 0 || p.indexOf("project-page-size.") === 0;
    });
    open = (open || []).slice();
    // a click counts; rows that only appeared (new table) come with no clicks
    (ctx.triggered || []).forEach(function (t) {
        var p = t.prop_id;
        if (p.indexOf('"project-expand"') < 0 || !t.value) { return; }
        var clicked = JSON.parse(p.slice(0, p.lastIndexOf(".")));
        var at = open.indexOf(clicked.sim);
        if (at < 0) { open.push(clicked.sim); } else { open.splice(at, 1); }
    });

    var words = (query || "").toLowerCase().split(/\s+/).filter(Boolean);
    var names = rowIds.map(function (i) { return i.sim; });
    var matching = names.filter(function (n) {
        var low = n.toLowerCase();
        return words.every(function (w) { return low.indexOf(w) >= 0; });
    });
    var perPage = parseInt(size, 10) || 10;
    var pages = Math.max(1, Math.ceil(matching.length / perPage));
    page = restart ? 1 : Math.min(Math.max(page || 1, 1), pages);
    var first = (page - 1) * perPage;
    var shown = {};
    matching.slice(first, first + perPage).forEach(function (n) { shown[n] = true; });

    var rowStyles = names.map(function (n) { return shown[n] ? null : {display: "none"}; });
    var rowClasses = names.map(function (n) {
        return "hive-run" + (open.indexOf(n) >= 0 ? " hive-open" : "");
    });
    var detailStyles = names.map(function (n) {
        return shown[n] && open.indexOf(n) >= 0 ? null : {display: "none"};
    });
    var chevrons = names.map(function (n) {
        return "hive-chevron" + (open.indexOf(n) >= 0 ? " hive-open" : "");
    });
    var text = !names.length ? "" : !matching.length
        ? "No simulation matches '" + query + "' (" + names.length + " in the study)"
        : "Showing " + (first + 1) + " to " + Math.min(first + perPage, matching.length) +
          " of " + matching.length + " simulations" +
          (words.length ? " (" + names.length + " in the study)" : "");
    var pagerStyle = pages > 1 ? null : {display: "none"};
    return [rowStyles, rowClasses, detailStyles, chevrons, text, pages, page, pagerStyle, open];
}
