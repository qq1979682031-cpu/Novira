/* ?selftest：走真实点击路径，验证详情面板能开、能关。 */
if (location.search.includes("selftest")) {
  (function () {
    var tries = 0;

    function report(text) {
      document.title = text;
    }

    function verify(api, list) {
      try {
        api.select(list[0]);
      } catch (e) {
        report("SELFTEST_ERR:select:" + e.message);
        return;
      }
      setTimeout(function () {
        var detail = document.getElementById("recordDetail");
        var opened = !!detail && !detail.hidden && getComputedStyle(detail).display !== "none";
        try {
          api.closeRecord();
        } catch (e) {
          report("SELFTEST_ERR:close:" + e.message);
          return;
        }
        var closed = !!detail && detail.hidden;
        report("SELFTEST:" + opened + "," + closed + "," + list.length);
      }, 1500);
    }

    function run() {
      var api = window.__nebula;
      if (!api) {
        if (++tries < 60) return setTimeout(run, 400);
        report("SELFTEST_ERR:__nebula missing");
        return;
      }
      var list;
      try {
        list = api.getNodes();
      } catch (e) {
        report("SELFTEST_ERR:nodes:" + e.message);
        return;
      }
      if (!list || !list.length) {
        if (++tries < 60) return setTimeout(run, 400);
        report("SELFTEST_ERR:no nodes");
        return;
      }
      verify(api, list);
    }

    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", run, { once: true });
    } else {
      run();
    }
  })();
}
