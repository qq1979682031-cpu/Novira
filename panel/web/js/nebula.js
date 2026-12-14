/* 只读测试入口：把真实交互路径露出来，不改渲染、不改数据。 */
(function () {
  "use strict";

  function closeRecord() {
    detailGeneration++;
    var el = document.getElementById("recordDetail");
    if (el) el.hidden = true;
  }

  function build() {
    // 真实点击路径：包装后的 select 会收起编辑面板并打开详情。
    var clickSelect = select;
    window.__nebula = {
      version: "v2",
      getNodes: function () { return nodes; },
      getEdges: function () { return edges; },
      select: function (target) {
        var node = null;
        if (target && typeof target === "object") {
          node = target;
        } else if (target != null) {
          var id = Number(target);
          node = nodes.find(function (x) { return Number(x.id) === id; }) || null;
        }
        if (!node) return false;
        clickSelect(node);
        return true;
      },
      showPanel: showPanel,
      hidePanel: hidePanel,
      openRecord: openRecord,
      closeRecord: closeRecord,
      state: function () {
        var detail = document.getElementById("recordDetail");
        var panel = document.getElementById("panel");
        return {
          nodes: nodes.length,
          edges: edges.length,
          selected: selected ? selected.id : null,
          detailOpen: !!detail && !detail.hidden,
          panelOpen: !!panel && getComputedStyle(panel).display !== "none",
          camera: { x: camera.x, y: camera.y, z: camera.z }
        };
      }
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", build, { once: true });
  } else {
    build();
  }
})();
