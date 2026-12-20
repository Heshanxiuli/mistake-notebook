/* 错题整理与导出工具 · 页面交互 */
(function () {
  "use strict";

  // ---------------------------------------------------------------- 提示条
  var toasts = document.getElementById("toasts");
  if (toasts) {
    setTimeout(function () {
      toasts.style.transition = "opacity .3s ease";
      toasts.style.opacity = "0";
      setTimeout(function () { toasts.remove(); }, 320);
    }, 2600);
  }

  // ---------------------------------------------------------------- 录入页：选图预览
  var fileInput = document.getElementById("id_image");
  var preview = document.getElementById("upload-preview");
  if (fileInput && preview) {
    fileInput.addEventListener("change", function () {
      var file = fileInput.files && fileInput.files[0];
      if (!file) {
        preview.hidden = true;
        return;
      }
      preview.src = URL.createObjectURL(file);
      preview.hidden = false;
    });
  }

  // ---------------------------------------------------------------- 录入页：科目严格单选（值 + 外观同步）
  var createForm = document.getElementById("create-form");
  if (createForm) {
    var subjectChips = createForm.querySelectorAll(".chips .chip");
    var syncSubjectChips = function () {
      Array.prototype.forEach.call(subjectChips, function (chip) {
        var input = chip.querySelector('input[name="subject"]');
        chip.classList.toggle("on", !!(input && input.checked));
      });
    };
    createForm.addEventListener("change", function (e) {
      if (e.target && e.target.name === "subject") syncSubjectChips();
    });
    syncSubjectChips();
  }

  // ---------------------------------------------------------------- 选题组卷：计数 / 全选 / 按日期全选
  var pickForm = document.getElementById("pick-form");
  var picked = document.getElementById("picked");
  if (pickForm && picked) {
    var boxes = function () {
      return Array.prototype.slice.call(pickForm.querySelectorAll('input[name="ids"]'));
    };

    var refresh = function () {
      picked.textContent = boxes().filter(function (b) { return b.checked; }).length;
    };

    pickForm.addEventListener("change", function (e) {
      if (e.target && e.target.name === "ids") refresh();
    });

    // 从打印预览某分组的「＋」过来：提交后回到预览时自动把排序面板支起来
    pickForm.addEventListener("submit", function () {
      if (pickForm.getAttribute("data-add-mode") === "1") {
        try { sessionStorage.setItem("sort-drawer-open", "1"); } catch (err) {}
      }
    });

    var selectAll = document.getElementById("select-all");
    if (selectAll) {
      selectAll.addEventListener("click", function () {
        var all = boxes();
        var every = all.length > 0 && all.every(function (b) { return b.checked; });
        all.forEach(function (b) { b.checked = !every; });
        selectAll.textContent = every ? "全选" : "取消全选";
        refresh();
      });
    }

    Array.prototype.forEach.call(
      document.querySelectorAll("[data-toggle-group]"),
      function (btn) {
        btn.addEventListener("click", function () {
          var group = document.querySelector(
            '[data-group="' + btn.getAttribute("data-toggle-group") + '"]'
          );
          if (!group) return;
          var list = Array.prototype.slice.call(group.querySelectorAll('input[name="ids"]'));
          var every = list.length > 0 && list.every(function (b) { return b.checked; });
          list.forEach(function (b) { b.checked = !every; });
          btn.classList.toggle("on", !every);
          refresh();
        });
      }
    );

    // 用 :has 做不到的状态同步（老浏览器兜底）
    pickForm.addEventListener("change", function () {
      Array.prototype.forEach.call(
        pickForm.querySelectorAll(".pick"),
        function (label) {
          var input = label.querySelector("input");
          label.classList.toggle("on", !!(input && input.checked));
        }
      );
    });

    refresh();
  }

  // ---------------------------------------------------------------- 打印预览：改名
  var nameForm = document.getElementById("name-form");
  if (nameForm) {
    var nameInput = nameForm.querySelector('input[name="title"]');
    var submitName = function () {
      if (nameInput && nameInput.value.trim() && nameInput.value !== nameInput.defaultValue) {
        nameForm.submit();
      }
    };
    if (nameInput) {
      nameInput.addEventListener("blur", submitName);
      nameInput.addEventListener("keydown", function (e) {
        if (e.key === "Enter") {
          e.preventDefault();
          nameInput.blur();
        }
      });
    }
  }

  // ---------------------------------------------------------------- 版本 / 年级下拉
  function closePickers(except) {
    Array.prototype.forEach.call(document.querySelectorAll(".picker.is-open"), function (picker) {
      if (picker === except) return;
      picker.classList.remove("is-open");
      var menu = picker.querySelector(".picker-menu");
      var btn = picker.querySelector(".picker-btn");
      if (menu) menu.hidden = true;
      if (btn) btn.setAttribute("aria-expanded", "false");
    });
  }

  document.addEventListener("click", function (e) {
    var item = e.target.closest(".picker-item");
    if (item) {
      var value = item.getAttribute("data-value");
      var form = item.closest("form");
      if (value && form) {
        var field = form.querySelector('input[name="grade"]');
        if (field) field.value = value;
        form.submit();
      }
      closePickers();
      return;
    }

    var btn = e.target.closest(".picker-btn");
    if (!btn) {
      closePickers();
      return;
    }
    var picker = btn.closest(".picker");
    var menu = picker.querySelector(".picker-menu");
    var willOpen = !picker.classList.contains("is-open");
    closePickers(picker);
    picker.classList.toggle("is-open", willOpen);
    if (menu) menu.hidden = !willOpen;
    btn.setAttribute("aria-expanded", willOpen ? "true" : "false");
  });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") closePickers();
  });

  // ---------------------------------------------------------------- 错题打印：某天超过 3 道时展开更多
  document.addEventListener("click", function (e) {
    var more = e.target.closest("[data-more-day]");
    if (!more) return;
    var group = more.closest(".date-group");
    if (!group) return;
    var open = group.classList.toggle("is-expanded");
    var count = more.getAttribute("data-more-count") || "";
    var label = more.getAttribute("data-more-label") || "更多错题";
    more.innerHTML =
      '<span class="more-ico"><svg class="ico"><use href="#i-down"/></svg></span>' +
      (open ? "收起" : label + "（" + count + "）");
  });

  // ---------------------------------------------------------------- 随堂练习：参考答案折叠
  document.addEventListener("click", function (e) {
    var toggle = e.target.closest("[data-answer-toggle]");
    if (!toggle) return;
    var card = toggle.closest(".ex-item");
    var panel = card && card.querySelector(".ex-answer");
    var isOpen = toggle.getAttribute("aria-expanded") === "true";
    toggle.setAttribute("aria-expanded", isOpen ? "false" : "true");
    var label = toggle.querySelector(".ex-toggle-label");
    if (label) label.textContent = isOpen ? "参考答案" : "收起答案";
    if (panel) panel.hidden = isOpen;
  });

  // ---------------------------------------------------------------- 分享
  var shareBtn = document.getElementById("share-btn");
  if (shareBtn) {
    shareBtn.addEventListener("click", function () {
      var title = shareBtn.getAttribute("data-title") || document.title;
      if (navigator.share) {
        navigator.share({ title: title, url: location.href }).catch(function () {});
      } else if (navigator.clipboard) {
        navigator.clipboard.writeText(title + " " + location.href).then(function () {
          shareBtn.textContent = "链接已复制";
        });
      } else {
        window.prompt("复制下面的链接分享", location.href);
      }
    });
  }
})();

/* ---------------------------------------------------------------- 打印预览：排序面板 / 格式下载 / 分享 */
(function () {
  var toast = function (msg) {
    var el = document.createElement("div");
    el.className = "toast-float";
    el.textContent = msg;
    document.body.appendChild(el);
    setTimeout(function () { el.remove(); }, 1900);
  };

  var drawer = document.getElementById("sort-drawer");
  var mask = document.getElementById("sort-mask");
  var setDrawer = function (open) {
    if (!drawer) return;
    drawer.classList.toggle("is-open", open);
    drawer.setAttribute("aria-hidden", open ? "false" : "true");
    if (mask) mask.hidden = !open;
  };
  var openBtn = document.getElementById("sort-open");
  var closeBtn = document.getElementById("sort-close");
  if (openBtn) openBtn.addEventListener("click", function () { setDrawer(true); });
  if (closeBtn) closeBtn.addEventListener("click", function () { setDrawer(false); });
  if (mask) mask.addEventListener("click", function () { setDrawer(false); });

  // 「添加分组」是整页 POST，回来时把面板按原样支起来，别让人以为闪退了
  if (drawer) {
    var addForm = drawer.querySelector(".drawer-add");
    if (addForm) {
      addForm.addEventListener("submit", function () {
        try { sessionStorage.setItem("sort-drawer-open", "1"); } catch (err) {}
      });
    }
    try {
      if (sessionStorage.getItem("sort-drawer-open") === "1") {
        sessionStorage.removeItem("sort-drawer-open");
        setDrawer(true);
      }
    } catch (err) {}
  }

  // 左侧的「按题型 / 按知识点 / 加入顺序 / 加入顺序 / 由易到难」原来都是整页跳转，
  // 一跳转面板状态就没了，看着像闪退。这里改成局部刷新：只换面板内容和右侧题目。
  var syncing = false;
  function syncSort(url, bust) {
    if (!drawer || syncing) return;
    syncing = true;
    drawer.classList.add("is-loading");
    drawer.classList.toggle("is-open", true);
    drawer.setAttribute("aria-hidden", "false");
    // 刚存完版式再拉同一个地址，别让浏览器拿缓存里的旧顺序糊弄人
    var target = url;
    if (bust) target += (url.indexOf("?") < 0 ? "?" : "&") + "_=" + Date.now();
    fetch(target, { headers: { "X-Requested-With": "fetch" }, cache: "no-store" })
      .then(function (r) { return r.text(); })
      .then(function (html) {
        var doc = new DOMParser().parseFromString(html, "text/html");

        var newTabs = doc.querySelector(".seg-tabs");
        var oldTabs = drawer.querySelector(".seg-tabs");
        if (newTabs && oldTabs) oldTabs.replaceWith(newTabs);

        var newRadios = doc.querySelector(".sort-radios");
        var oldRadios = drawer.querySelector(".sort-radios");
        if (newRadios && oldRadios) oldRadios.replaceWith(newRadios);

        var newList = doc.querySelector(".drawer-list");
        var oldList = drawer.querySelector(".drawer-list");
        if (newList && oldList) oldList.replaceWith(newList);

        var newGroups = doc.querySelector(".sheet-groups");
        var oldGroups = document.querySelector(".sheet-groups");
        var sheet = document.querySelector(".preview-sheet");
        if (newGroups && oldGroups) oldGroups.replaceWith(newGroups);
        else if (newGroups && sheet && sheet.parentNode) sheet.parentNode.insertBefore(newGroups, sheet);
        else if (!newGroups && oldGroups) oldGroups.remove();

        var newSheet = doc.querySelector(".preview-sheet");
        if (newSheet && sheet) sheet.innerHTML = newSheet.innerHTML;

        // 参考答案与解析里的题号也跟着新顺序走
        var newAns = doc.querySelector("#answer-sheet");
        var oldAns = document.querySelector("#answer-sheet");
        if (newAns && oldAns) oldAns.innerHTML = newAns.innerHTML;
        else if (newAns && !oldAns && sheet && sheet.parentNode) {
          sheet.parentNode.insertBefore(newAns, sheet.nextSibling);
        } else if (!newAns && oldAns) oldAns.remove();

        var newDl = doc.querySelector("#download-form");
        if (newDl) {
          ["group", "sort"].forEach(function (name) {
            var from = newDl.querySelector('input[name="' + name + '"]');
            var to = document.querySelector('#download-form input[name="' + name + '"]');
            if (from && to) to.value = from.value;
          });
        }

        // 面板的分组方式跟着一起更新，后面拖完保存才不会存错组
        var newDrawer = doc.querySelector("#sort-drawer");
        if (newDrawer && newDrawer.getAttribute("data-mode")) {
          drawer.setAttribute("data-mode", newDrawer.getAttribute("data-mode"));
        }

        if (window.history && history.replaceState) {
          history.replaceState(null, "", url);
        }
      })
      .catch(function () {
        // 局部刷新失败就老老实实整页跳，至少结果是对的
        window.location.href = url;
      })
      .then(function () {
        syncing = false;
        drawer.classList.remove("is-loading");
      });
  }

  if (drawer) {
    drawer.addEventListener("click", function (e) {
      var minus = e.target.closest(".group-op-del");
      if (minus) {
        e.preventDefault();
        var group = minus.closest(".sort-group");
        if (!group) return;
        var wasOn = group.classList.contains("is-removing");
        Array.prototype.forEach.call(drawer.querySelectorAll(".sort-group.is-removing"), function (g) {
          g.classList.remove("is-removing");
          var b = g.querySelector(".group-op-del");
          if (b) b.setAttribute("aria-pressed", "false");
        });
        if (!wasOn) {
          group.classList.add("is-removing");
          minus.setAttribute("aria-pressed", "true");
          toast("点题号右上角的小减号，就能删掉那道题");
        }
        return;
      }
      var link = e.target.closest(".seg, .radio");
      if (!link) return;
      var href = link.getAttribute("href");
      if (!href) return;
      e.preventDefault();
      syncSort(link.href);
    });
  }

  document.addEventListener("click", function (e) {
    var chip = e.target.closest("[data-jump]");
    if (!chip) return;
    // 刚拖完那一下不算点击，别又跳一次
    if (Date.now() - lastDragEnd < 350) {
      e.preventDefault();
      return;
    }
    e.preventDefault();
    var removing = chip.closest(".sort-group.is-removing");
    if (removing) {
      askRemoveChip(chip, removing);
      return;
    }
    var target = document.getElementById("q-" + chip.getAttribute("data-jump"));
    if (!target) return;
    // 只跳转、不收起面板，面板留着才好接着点别的
    target.scrollIntoView({ behavior: "smooth", block: "center" });
    target.classList.add("is-flash");
    setTimeout(function () { target.classList.remove("is-flash"); }, 1200);
  });

  /* 分组名双击改名；分组 / 题号长按拖动排序 */
  var layoutUrl = drawer ? drawer.getAttribute("data-layout-url") : "";
  var longPressMs = 320;
  var lastDragEnd = 0;
  var dragState = null;

  // 面板里切「按题型 / 按知识点」是局部刷新，data-mode 不会跟着变，
  // 所以每次保存都按地址栏里当前的 group 现算，免得存到别的分组方式上。
  function currentMode() {
    var m = null;
    try {
      m = new URLSearchParams(window.location.search).get("group");
    } catch (err) {
      m = null;
    }
    return m || (drawer && drawer.getAttribute("data-mode")) || "order";
  }

  function csrfToken() {
    var input = document.querySelector('input[name="csrfmiddlewaretoken"]');
    if (input && input.value) return input.value;
    var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : "";
  }

  function readGroups() {
    var out = [];
    var root = drawer ? drawer.querySelector(".drawer-list") : null;
    if (!root) return out;
    Array.prototype.forEach.call(root.querySelectorAll(".sort-group"), function (g) {
      var nameEl = g.querySelector(".group-name");
      var ids = [];
      Array.prototype.forEach.call(g.querySelectorAll(".num-chip"), function (c) {
        var id = parseInt(c.getAttribute("data-id"), 10);
        if (id) ids.push(id);
      });
      out.push({ name: nameEl ? nameEl.textContent.trim() : "", ids: ids });
    });
    return out;
  }

  function layoutSignature(groups) {
    return groups.map(function (g) { return g.name + ":" + g.ids.join(","); }).join("|");
  }

  function saveLayout() {
    if (!layoutUrl) return;
    var groups = readGroups();
    fetch(layoutUrl, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": csrfToken(),
        "X-Requested-With": "fetch"
      },
      body: JSON.stringify({ mode: currentMode(), groups: groups })
    })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.ok) throw new Error("保存失败");
        // 让服务端重新编号：面板题号、右侧题目顺序、分组标签一起刷新
        syncSort(location.pathname + location.search, true);
      })
      .catch(function () { window.alert("新的排序没保存上，稍后再试一次"); });
  }

  function startGroupRename(span) {
    var old = span.textContent.trim();
    var input = document.createElement("input");
    input.className = "group-rename-input";
    input.value = old;
    input.maxLength = 20;
    span.replaceWith(input);
    input.focus();
    input.select();

    var done = false;
    function finish(value, save) {
      if (done) return;
      done = true;
      var back = document.createElement("span");
      back.className = "group-name";
      back.title = "双击改名，长按拖动";
      back.textContent = value;
      if (input.parentNode) input.replaceWith(back);
      if (save && value !== old) saveLayout();
    }

    input.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") {
        ev.preventDefault();
        finish(input.value.trim() || old, true);
      }
      if (ev.key === "Escape") finish(old, false);
    });
    input.addEventListener("blur", function () {
      finish(input.value.trim() || old, true);
    });
  }

  function makeGhost(el, kind) {
    var ghost = document.createElement("div");
    ghost.className = "sort-drag-ghost";
    if (kind === "group") {
      var name = el.querySelector(".group-name");
      ghost.textContent = name ? name.textContent.trim() : "";
    } else {
      ghost.textContent = el.textContent.trim();
    }
    document.body.appendChild(ghost);
    return ghost;
  }

  function clearDropTarget() {
    if (!drawer) return;
    Array.prototype.forEach.call(drawer.querySelectorAll(".sort-group.is-drop-target"), function (g) {
      g.classList.remove("is-drop-target");
    });
  }

  function beginDrag(el, kind, ev) {
    dragState = {
      el: el,
      kind: kind,
      start: layoutSignature(readGroups()),
      ghost: makeGhost(el, kind)
    };
    el.classList.add("is-dragging");
    document.body.classList.add("is-sorting");
    try { window.getSelection().removeAllRanges(); } catch (err) {}
    document.addEventListener("pointermove", onDragMove, true);
    document.addEventListener("pointerup", onDragEnd, true);
    document.addEventListener("pointercancel", onDragEnd, true);
    onDragMove(ev);
  }

  function moveGroup(el, y) {
    var root = el.parentNode;
    var others = Array.prototype.slice
      .call(root.querySelectorAll(".sort-group"))
      .filter(function (g) { return g !== el; });
    var before = null;
    for (var i = 0; i < others.length; i++) {
      var r = others[i].getBoundingClientRect();
      if (y < r.top + r.height / 2) { before = others[i]; break; }
    }
    if (before) root.insertBefore(el, before);
    else root.appendChild(el);
  }

  function moveChip(chip, x, y) {
    var hit = document.elementFromPoint(x, y);
    var group = hit ? hit.closest(".sort-group") : null;
    if (!group || !drawer || !drawer.contains(group)) return;
    var box = group.querySelector(".num-chips");
    if (!box) return;
    clearDropTarget();
    group.classList.add("is-drop-target");
    var hint = box.querySelector(".chips-hint");
    if (hint) hint.remove();
    var siblings = Array.prototype.slice
      .call(box.querySelectorAll(".num-chip"))
      .filter(function (c) { return c !== chip; });
    var before = null;
    for (var i = 0; i < siblings.length; i++) {
      var r = siblings[i].getBoundingClientRect();
      var sameRow = y >= r.top && y <= r.bottom;
      if (y < r.top) { before = siblings[i]; break; }
      if (sameRow && x < r.left + r.width / 2) { before = siblings[i]; break; }
    }
    if (before) box.insertBefore(chip, before);
    else box.appendChild(chip);
  }

  function onDragMove(ev) {
    if (!dragState) return;
    if (ev.cancelable) ev.preventDefault();
    if (dragState.ghost) {
      dragState.ghost.style.left = ev.clientX + "px";
      dragState.ghost.style.top = ev.clientY + "px";
    }
    if (dragState.kind === "group") moveGroup(dragState.el, ev.clientY);
    else moveChip(dragState.el, ev.clientX, ev.clientY);
  }

  function refreshHints() {
    if (!drawer) return;
    Array.prototype.forEach.call(drawer.querySelectorAll(".num-chips"), function (box) {
      var hasChip = !!box.querySelector(".num-chip");
      var hint = box.querySelector(".chips-hint");
      if (!hasChip && !hint) {
        var span = document.createElement("span");
        span.className = "chips-hint";
        span.textContent = "把题号拖到这里";
        box.appendChild(span);
      } else if (hasChip && hint) {
        hint.remove();
      }
    });
  }

  function onDragEnd() {
    if (!dragState) return;
    var el = dragState.el;
    var before = dragState.start;
    var ghost = dragState.ghost;
    el.classList.remove("is-dragging");
    document.body.classList.remove("is-sorting");
    if (ghost && ghost.parentNode) ghost.parentNode.removeChild(ghost);
    clearDropTarget();
    document.removeEventListener("pointermove", onDragMove, true);
    document.removeEventListener("pointerup", onDragEnd, true);
    document.removeEventListener("pointercancel", onDragEnd, true);
    dragState = null;
    lastDragEnd = Date.now();
    refreshHints();
    if (layoutSignature(readGroups()) !== before) saveLayout();
    else toast("位置没变：按住题号拖到别的分组或别的位置再松手");
  }

  function watchLongPress(ev) {
    if (ev.button !== undefined && ev.button !== 0) return;
    if (dragState) return;
    if (ev.target.closest(".group-op") || ev.target.closest(".sort-group.is-removing")) return;
    var chip = ev.target.closest(".num-chip");
    var name = ev.target.closest(".group-name");
    // 拖分组名时搬的是整个分组（连名字带下面那排题号），不是那个 span 本身
    var el = chip || (name ? name.closest(".sort-group") : null);
    if (!el || el.closest(".group-rename-input")) return;

    var sx = ev.clientX;
    var sy = ev.clientY;
    var timer = setTimeout(function () {
      stopWatch();
      beginDrag(el, chip ? "chip" : "group", ev);
    }, longPressMs);

    function stopWatch() {
      clearTimeout(timer);
      document.removeEventListener("pointermove", preMove, true);
      document.removeEventListener("pointerup", stopWatch, true);
      document.removeEventListener("pointercancel", stopWatch, true);
    }
    function preMove(e2) {
      if (Math.abs(e2.clientX - sx) + Math.abs(e2.clientY - sy) > 8) stopWatch();
    }
    document.addEventListener("pointermove", preMove, true);
    document.addEventListener("pointerup", stopWatch, true);
    document.addEventListener("pointercancel", stopWatch, true);
  }

  if (drawer) {
    drawer.addEventListener("pointerdown", watchLongPress);
    // 题号是链接、分组名是文字：长按时别让浏览器拉起原生链接拖拽 / 选字 / 右键菜单，不然拖到一半就被它打断
    drawer.addEventListener("dragstart", function (e) {
      if (e.target.closest(".num-chip, .group-name")) e.preventDefault();
    });
    drawer.addEventListener("contextmenu", function (e) {
      if (e.target.closest(".num-chip, .group-name")) e.preventDefault();
    });
    drawer.addEventListener("dblclick", function (e) {
      var name = e.target.closest(".group-name");
      if (!name) return;
      e.preventDefault();
      startGroupRename(name);
    });
  }

  // 某分组点了「－」以后，再点带小减号的题号：先确认，再把这道题从练习里删掉
  var removeUrl = drawer ? drawer.getAttribute("data-remove-url") : "";
  var removeDlg = document.getElementById("dlg-remove-q");
  var removeText = document.getElementById("remove-q-text");
  var removeOk = document.getElementById("remove-q-ok");
  var pendingRemove = null;

  function askRemoveChip(chip, group) {
    if (!removeDlg) return;
    // 提示条别压在确认弹窗上
    Array.prototype.forEach.call(document.querySelectorAll(".toast-float"), function (el) { el.remove(); });
    var no = chip.getAttribute("data-jump") || chip.textContent.trim();
    var nameEl = group.querySelector(".group-name");
    var groupName = nameEl ? nameEl.textContent.trim() : "这个分组";
    pendingRemove = { id: parseInt(chip.getAttribute("data-id"), 10) };
    if (removeText) {
      removeText.textContent =
        "把第 " + no + " 题从「" + groupName + "」里删掉？卷面里的这道题和对应答案会一起删掉，错题本里的原题还在。";
    }
    removeDlg.hidden = false;
  }

  if (removeDlg) {
    removeDlg.addEventListener("click", function (e) {
      if (e.target === removeDlg || e.target.closest("[data-close]")) {
        removeDlg.hidden = true;
        pendingRemove = null;
      }
    });
  }

  if (removeOk && removeDlg) {
    removeOk.addEventListener("click", function () {
      if (!pendingRemove || !removeUrl) return;
      var target = pendingRemove;
      removeOk.disabled = true;
      fetch(removeUrl, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken(),
          "X-Requested-With": "fetch"
        },
        body: JSON.stringify({ id: target.id, mode: currentMode() })
      })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (!data.ok) throw new Error(data.error || "删除失败");
          removeDlg.hidden = true;
          pendingRemove = null;
          toast("已从这份练习里删掉这道题");
          syncSort(location.pathname + location.search, true);
        })
        .catch(function (err) {
          window.alert((err && err.message) || "删除没成功，稍后再试一次");
        })
        .then(function () { removeOk.disabled = false; });
    });
  }

  var bindDialog = function (btnId, dlgId) {
    var btn = document.getElementById(btnId);
    var dlg = document.getElementById(dlgId);
    if (!btn || !dlg) return;
    btn.addEventListener("click", function () { dlg.hidden = false; });
    dlg.addEventListener("click", function (e) {
      if (e.target === dlg || e.target.closest("[data-close]")) dlg.hidden = true;
    });
  };
  bindDialog("download-open", "dlg-download");
  bindDialog("share-open", "dlg-share");
  bindDialog("answers-open", "dlg-answers");

  var formatChips = document.querySelectorAll("[data-format-chips] .chip");
  Array.prototype.forEach.call(formatChips, function (chip) {
    chip.addEventListener("click", function () {
      Array.prototype.forEach.call(formatChips, function (c) { c.classList.remove("is-on"); });
      chip.classList.add("is-on");
    });
  });

  var CLASS_CONTACTS = [];
  var classDataEl = document.getElementById("class-contacts-data");
  if (classDataEl) {
    try { CLASS_CONTACTS = JSON.parse(classDataEl.textContent) || []; } catch (e) { CLASS_CONTACTS = []; }
  }
  var CONTACTS = {
    "微信": [{ name: "张老师" }, { name: "六年级 3 班 家长群" }, { name: "同桌 小雨" }],
    "QQ": [{ name: "数学老师" }, { name: "错题互助群" }, { name: "同桌 小雨" }],
    "班级": CLASS_CONTACTS
  };
  var currentApp = "微信";
  var currentContact = "";
  var currentClassId = "";
  var contactsBox = document.querySelector("[data-share-contacts]");
  var renderContacts = function () {
    if (!contactsBox) return;
    contactsBox.innerHTML = "";
    currentContact = "";
    currentClassId = "";
    var items = CONTACTS[currentApp] || [];
    if (!items.length) {
      var empty = document.createElement("p");
      empty.className = "small muted";
      empty.style.margin = "2px 0 4px";
      empty.textContent = currentApp === "班级"
        ? "还没有创建班级，先去管理后台「创建班级」建一个"
        : "没有可选的联系人";
      contactsBox.appendChild(empty);
      return;
    }
    items.forEach(function (item) {
      var row = document.createElement("div");
      row.className = "contact-row";
      var avatar = document.createElement("span");
      avatar.className = "avatar";
      var label = document.createElement("span");
      label.className = "contact-name";
      label.textContent = item.name || item.label || "";
      avatar.textContent = label.textContent.slice(0, 1);
      row.appendChild(avatar);
      var info = document.createElement("span");
      info.className = "contact-info";
      info.appendChild(label);
      if (item.sub) {
        var sub = document.createElement("span");
        sub.className = "contact-sub";
        sub.textContent = item.sub;
        info.appendChild(sub);
      }
      row.appendChild(info);
      row.addEventListener("click", function () {
        Array.prototype.forEach.call(contactsBox.children, function (c) {
          c.classList.remove("is-on");
        });
        row.classList.add("is-on");
        currentContact = item.name || item.label || "";
        currentClassId = item.id || "";
      });
      contactsBox.appendChild(row);
    });
  };
  renderContacts();

  var appBtns = document.querySelectorAll("[data-share-apps] [data-app]");
  Array.prototype.forEach.call(appBtns, function (btn) {
    btn.addEventListener("click", function () {
      Array.prototype.forEach.call(appBtns, function (b) { b.classList.remove("is-on"); });
      btn.classList.add("is-on");
      currentApp = btn.getAttribute("data-app");
      renderContacts();
    });
  });

  var shareCsrf = function () {
    var input = document.querySelector('input[name="csrfmiddlewaretoken"]');
    if (input) return input.value;
    var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : "";
  };

  var sendBtn = document.getElementById("send-share");
  if (sendBtn) {
    sendBtn.addEventListener("click", function () {
      var dlg = document.getElementById("dlg-share");
      if (currentApp === "班级") {
        if (!currentClassId) { toast("先选一个班级"); return; }
        var url = dlg ? dlg.getAttribute("data-share-url") : "";
        if (!url) { toast("当前页面不能转发到班级"); return; }
        var body = new FormData();
        body.append("classroom", currentClassId);
        body.append("csrfmiddlewaretoken", shareCsrf());
        sendBtn.disabled = true;
        fetch(url, {
          method: "POST",
          body: body,
          credentials: "same-origin",
          headers: { "X-CSRFToken": shareCsrf() }
        }).then(function (r) {
          return r.json();
        }).then(function (data) {
          sendBtn.disabled = false;
          if (data && data.ok) {
            if (dlg) dlg.hidden = true;
            toast(data.message || "已转发到班级");
          } else {
            toast((data && data.error) || "转发失败，再试一次");
          }
        }).catch(function () {
          sendBtn.disabled = false;
          toast("转发失败，检查一下网络");
        });
        return;
      }
      if (!currentContact) { toast("先选一个联系人"); return; }
      if (dlg) dlg.hidden = true;
      toast("已通过" + currentApp + "发送给 " + currentContact + "（演示）");
    });
  }

  var copyBtn = document.getElementById("copy-link");
  if (copyBtn) {
    copyBtn.addEventListener("click", function () {
      var text = document.title + " " + location.href;
      if (navigator.clipboard) {
        navigator.clipboard.writeText(text).then(
          function () { toast("链接已复制"); },
          function () { window.prompt("复制下面的链接", location.href); }
        );
      } else {
        window.prompt("复制下面的链接", location.href);
      }
    });
  }

  /* 班级卡片上的「复制」邀请码按钮 */
  document.addEventListener("click", function (e) {
    var btn = e.target.closest ? e.target.closest("[data-copy-code]") : null;
    if (!btn) return;
    var code = btn.getAttribute("data-copy-code") || "";
    if (!code) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(code).then(
        function () { toast("邀请码 " + code + " 已复制"); },
        function () { window.prompt("复制邀请码", code); }
      );
    } else {
      window.prompt("复制邀请码", code);
    }
  });
})();

/* ---------------------------------------------------------------- 通用删除确认 */
(function () {
  var dlg = document.getElementById("dlg-confirm");
  if (!dlg) return;
  var textEl = document.getElementById("dlg-confirm-text");
  var okBtn = document.getElementById("dlg-confirm-ok");
  var pending = null;

  function close() {
    dlg.hidden = true;
    pending = null;
  }

  Array.prototype.forEach.call(document.querySelectorAll("form[data-confirm]"), function (form) {
    form.addEventListener("submit", function (e) {
      if (form.dataset.confirmed === "1") {
        form.dataset.confirmed = "";
        return;
      }
      e.preventDefault();
      pending = form;
      textEl.textContent = form.getAttribute("data-confirm") || "确定删除？";
      dlg.hidden = false;
    });
  });

  okBtn.addEventListener("click", function () {
    var form = pending;
    close();
    if (form) {
      form.dataset.confirmed = "1";
      form.submit();
    }
  });

  dlg.addEventListener("click", function (e) {
    if (e.target === dlg || e.target.closest("[data-close]")) close();
  });
})();


/* ---------------------------------------------------------------- 文档页/文件夹页：左滑删除 + 双击改名 */
(function () {
  var cards = document.querySelectorAll("[data-swipe]");
  var names = document.querySelectorAll("[data-rename-url]");
  if (!cards.length && !names.length) return;

  function csrfToken() {
    var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : "";
  }

  function closeAll(except) {
    Array.prototype.forEach.call(cards, function (card) {
      if (card !== except) card.classList.remove("is-swiped");
    });
  }

  function makeNameSpan(url, text, cls) {
    var span = document.createElement("span");
    span.className = cls || "folder-name";
    span.setAttribute("data-rename-url", url);
    span.title = "双击改名";
    span.textContent = text;
    span.addEventListener("dblclick", function (e) {
      e.stopPropagation();
      startEdit(span);
    });
    return span;
  }

  function startEdit(span) {
    var url = span.getAttribute("data-rename-url");
    var cls = span.className;
    var old = span.textContent.trim();
    var input = document.createElement("input");
    input.className = "folder-rename-input";
    if (cls.indexOf("row-name-edit") >= 0) input.classList.add("row-rename-input");
    input.value = old;
    input.maxLength = 30;
    span.replaceWith(input);
    input.focus();
    input.select();

    var done = false;
    function finish(name) {
      input.replaceWith(makeNameSpan(url, name, cls));
    }
    function commit() {
      if (done) return;
      done = true;
      var value = input.value.trim();
      if (!value || value === old) {
        finish(old);
        return;
      }
      fetch(url, {
        method: "POST",
        headers: {
          "X-CSRFToken": csrfToken(),
          "Content-Type": "application/x-www-form-urlencoded"
        },
        body: "name=" + encodeURIComponent(value)
      })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (!data.ok) throw new Error(data.error || "改名失败");
          finish(data.name);
        })
        .catch(function (err) {
          finish(old);
          window.alert(err.message);
        });
    }

    input.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") {
        ev.preventDefault();
        commit();
      }
      if (ev.key === "Escape") {
        done = true;
        finish(old);
      }
    });
    input.addEventListener("blur", commit);
  }

  Array.prototype.forEach.call(names, function (span) {
    span.addEventListener("dblclick", function (e) {
      e.stopPropagation();
      startEdit(span);
    });
  });

  Array.prototype.forEach.call(cards, function (card) {
    var inner = card.querySelector(".swipe-inner");
    var locked = card.classList.contains("is-locked");
    var startX = 0;
    var startY = 0;
    var dx = 0;
    var dragging = false;

    if (!locked && inner) {
      inner.addEventListener("pointerdown", function (e) {
        if (e.target.closest(".folder-go") || e.target.closest(".row-go")) return;
        if (e.target.closest(".folder-rename-input")) return;
        dragging = true;
        startX = e.clientX;
        startY = e.clientY;
        dx = 0;
        inner.style.transition = "none";
      });

      inner.addEventListener("pointermove", function (e) {
        if (!dragging) return;
        dx = e.clientX - startX;
        if (Math.abs(e.clientY - startY) > Math.abs(dx) + 6) {
          dragging = false;
          inner.style.transition = "";
          inner.style.marginRight = "";
          return;
        }
        if (dx > 0) dx = 0;
        if (dx < -110) dx = -110;
        inner.style.marginRight = (-dx) + "px";
      });

      var endSwipe = function () {
        if (!dragging) return;
        dragging = false;
        inner.style.transition = "";
        inner.style.marginRight = "";
        if (dx < -36) {
          closeAll(card);
          card.classList.add("is-swiped");
        } else {
          card.classList.remove("is-swiped");
        }
      };
      inner.addEventListener("pointerup", endSwipe);
      inner.addEventListener("pointercancel", endSwipe);
    }

    document.addEventListener("pointerdown", function (e) {
      if (!card.contains(e.target)) card.classList.remove("is-swiped");
    });
  });
})();
/* ---------------------------------------------------------------- 文档预览页：Word 就地编辑保存 */
(function () {
  var btn = document.getElementById("doc-edit");
  var frame = document.getElementById("doc-frame");
  if (!btn || !frame) return;
  var url = btn.getAttribute("data-save-url");
  var editing = false;
  var toast = function (msg) {
    var el = document.createElement("div");
    el.className = "toast-float";
    el.textContent = msg;
    document.body.appendChild(el);
    setTimeout(function () { el.remove(); }, 1900);
  };

  function csrfToken() {
    var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : "";
  }
  function body() {
    try { return frame.contentDocument && frame.contentDocument.body; } catch (e) { return null; }
  }

  btn.addEventListener("click", function () {
    var b = body();
    if (!b) return;
    if (!editing) {
      editing = true;
      b.setAttribute("contenteditable", "true");
      b.style.outline = "none";
      b.focus();
      btn.textContent = "保存";
      btn.classList.add("is-on");
      toast("可以直接改内容，改完点「保存」");
      return;
    }
    btn.disabled = true;
    fetch(url, {
      method: "POST",
      headers: {
        "X-CSRFToken": csrfToken(),
        "Content-Type": "application/x-www-form-urlencoded"
      },
      body: "html=" + encodeURIComponent(b.innerHTML)
    })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.ok) throw new Error(data.error || "保存失败");
        editing = false;
        b.removeAttribute("contenteditable");
        btn.textContent = "编辑";
        btn.classList.remove("is-on");
        toast("已保存");
      })
      .catch(function (err) { window.alert(err.message); })
      .then(function () { btn.disabled = false; });
  });
})();
/* ---------------------------------------------------------------- 编辑资料：选完头像立刻预览 */
(function () {
  var input = document.getElementById("avatar-input");
  var box = document.getElementById("avatar-preview");
  if (!input || !box) return;
  input.addEventListener("change", function () {
    var file = input.files && input.files[0];
    if (!file) return;
    var url = URL.createObjectURL(file);
    var img = box.querySelector("img");
    if (!img) {
      box.textContent = "";
      img = document.createElement("img");
      box.appendChild(img);
    }
    img.onload = function () { URL.revokeObjectURL(url); };
    img.src = url;
    img.alt = "新头像预览";
  });
})();

// 功能反馈：选完截图立刻在页面里预览
(function () {
  var input = document.getElementById("shot-input");
  var box = document.getElementById("shot-preview");
  var img = document.getElementById("shot-img");
  var label = document.getElementById("shot-label");
  if (!input || !box || !img) return;
  input.addEventListener("change", function () {
    var file = input.files && input.files[0];
    if (!file) {
      box.hidden = true;
      img.removeAttribute("src");
      if (label) label.textContent = "选择截图";
      return;
    }
    if (label) label.textContent = "已选择：" + file.name;
    var url = URL.createObjectURL(file);
    img.onload = function () { URL.revokeObjectURL(url); };
    img.src = url;
    img.alt = "截图预览";
    box.hidden = false;
  });
})();

/* ---------------------------------------------------------------- 文件夹详情：批量删除态 */
(function () {
  var btn = document.getElementById("folder-batch-toggle");
  var card = document.querySelector(".folder-card");
  var clearForm = document.getElementById("folder-clear-form");
  if (!btn || !card) return;
  btn.addEventListener("click", function () {
    var on = card.classList.toggle("is-batch");
    btn.classList.toggle("is-on", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    if (on && clearForm) {
      // 进删除态的同时弹「取消/确定」，确认了才真的清空这个文件夹
      if (clearForm.requestSubmit) clearForm.requestSubmit();
      else clearForm.submit();
    }
  });
})();

/* 录入页「+ 添加」小面板：点外面就收起来 */
(function () {
  var wraps = document.querySelectorAll(".label-add-wrap");
  if (!wraps.length) return;
  document.addEventListener("click", function (e) {
    wraps.forEach(function (w) {
      if (w.open && !w.contains(e.target)) w.open = false;
    });
  });
})();

/* ---------------------------------------------------------------- 录入页：来源 / 掌握程度的加、减、改名 */
(function () {
  var form = document.getElementById("create-form");
  if (!form) return;
  var csrfEl = form.querySelector("[name=csrfmiddlewaretoken]");
  var token = csrfEl ? csrfEl.value : "";

  function boxOf(kind) { return document.getElementById(kind + "-chips"); }

  function makeDelBtn() {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "chip-del";
    b.setAttribute("data-tag-del", "");
    b.setAttribute("aria-label", "删除这个标签");
    b.innerHTML = '<svg class="ico"><use href="#i-minus"/></svg>';
    return b;
  }

  function makeText(text, renameUrl) {
    var span = document.createElement("span");
    span.className = "chip-text";
    span.textContent = text;
    if (renameUrl) {
      span.title = "双击改名";
      span.setAttribute("data-rename-url", renameUrl);
    } else {
      span.title = "双击改名";
    }
    return span;
  }

  function dropEmpty(box) {
    var empty = box.querySelector("[data-empty]");
    if (empty) empty.remove();
  }

  function addTagChip(name) {
    var box = boxOf("tag");
    if (!box) return;
    var exist = box.querySelector('.chip[data-name="' + name.replace(/"/g, '\\"') + '"]');
    if (exist) {
      var cb = exist.querySelector("input");
      if (cb) cb.checked = true;
      return;
    }
    var label = document.createElement("label");
    label.className = "chip";
    label.setAttribute("data-name", name);
    label.setAttribute("data-saved", "0");
    var input = document.createElement("input");
    input.type = "checkbox";
    input.name = "new_tags";
    input.value = name;
    input.checked = true;
    label.appendChild(input);
    label.appendChild(makeText(name));
    label.appendChild(makeDelBtn());
    dropEmpty(box);
    box.appendChild(label);
  }

  function addStatusChip(text) {
    var box = boxOf("status");
    if (!box) return;
    var inputs = box.querySelectorAll("input[name=status]");
    Array.prototype.forEach.call(inputs, function (i) {
      i.checked = false;
      i.closest(".chip").classList.remove("on");
    });
    var exist = null;
    Array.prototype.forEach.call(inputs, function (i) {
      if (i.value === text && i.closest(".chip").getAttribute("data-custom") === "1") exist = i;
    });
    if (exist) {
      exist.checked = true;
      exist.closest(".chip").classList.add("on");
      return;
    }
    var label = document.createElement("label");
    label.className = "chip on";
    label.setAttribute("data-custom", "1");
    var input = document.createElement("input");
    input.type = "radio";
    input.name = "status";
    input.value = text;
    input.checked = true;
    label.appendChild(input);
    label.appendChild(makeText(text));
    label.appendChild(makeDelBtn());
    box.appendChild(label);
  }

  // 添加面板：确认保留、取消丢掉
  Array.prototype.forEach.call(document.querySelectorAll("[data-add-ok]"), function (btn) {
    btn.addEventListener("click", function () {
      var kind = btn.getAttribute("data-add-ok");
      var panel = btn.closest(".add-panel");
      var input = panel.querySelector("[data-add-input]");
      var text = (input.value || "").trim();
      if (!text) { input.focus(); return; }
      text = text.slice(0, kind === "status" ? 12 : 30);
      if (kind === "status") addStatusChip(text);
      else addTagChip(text);
      input.value = "";
      var wrap = panel.closest("details");
      if (wrap) wrap.open = false;
    });
  });

  Array.prototype.forEach.call(document.querySelectorAll("[data-add-cancel]"), function (btn) {
    btn.addEventListener("click", function () {
      var panel = btn.closest(".add-panel");
      var input = panel.querySelector("[data-add-input]");
      input.value = "";
      var wrap = panel.closest("details");
      if (wrap) wrap.open = false;
    });
  });

  // 减号：进删除态，标签上才冒出小减号
  Array.prototype.forEach.call(document.querySelectorAll("[data-del-toggle]"), function (btn) {
    btn.addEventListener("click", function () {
      var box = boxOf(btn.getAttribute("data-del-toggle"));
      if (!box) return;
      var on = box.classList.toggle("is-delmode");
      btn.classList.toggle("is-on", on);
    });
  });

  function askConfirm(text) {
    return new Promise(function (resolve) {
      var dlg = document.getElementById("dlg-confirm");
      var ok = document.getElementById("dlg-confirm-ok");
      var txt = document.getElementById("dlg-confirm-text");
      if (!dlg || !ok) { resolve(true); return; }
      if (txt) txt.textContent = text;
      dlg.hidden = false;
      function finish(v) {
        dlg.hidden = true;
        ok.removeEventListener("click", yes);
        dlg.removeEventListener("click", no);
        resolve(v);
      }
      function yes() { finish(true); }
      function no(e) {
        if (e.target === dlg || e.target.closest("[data-close]")) finish(false);
      }
      ok.addEventListener("click", yes);
      dlg.addEventListener("click", no);
    });
  }

  // 点标签上的小减号删掉它
  document.addEventListener("click", function (e) {
    var del = e.target.closest(".chip-del");
    if (!del) return;
    e.preventDefault();
    e.stopPropagation();
    var chip = del.closest(".chip");
    if (!chip) return;
    var nameEl = chip.querySelector(".chip-text");
    var name = nameEl ? nameEl.textContent.trim() : "这个标签";
    var url = del.getAttribute("data-del-url");
    var box = chip.parentNode;
    // 删掉的是当前选中的自定义掌握程度，就把「略懂」补回选中
    if (box.getAttribute("data-kind") === "status") {
      var inp = chip.querySelector("input");
      if (inp && inp.checked) {
        var first = box.querySelector("input[name=status]");
        if (first && first !== inp) {
          first.checked = true;
          first.closest(".chip").classList.add("on");
        }
      }
    }
    if (!url) {
      chip.remove();
      return;
    }
    askConfirm("删除标签「" + name + "」？用过它的错题会一起少掉这个来源。").then(function (ok) {
      if (!ok) return;
      fetch(url, {
        method: "POST",
        headers: { "X-CSRFToken": token, "X-Requested-With": "fetch" }
      })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (!data.ok) throw new Error(data.error || "删除失败");
          chip.remove();
          if (!box.querySelector(".chip")) {
            var note = document.createElement("span");
            note.className = "chip-empty";
            note.setAttribute("data-empty", "");
            note.textContent = "还没有来源，点右上「添加」写一个";
            box.appendChild(note);
          }
        })
        .catch(function (err) { window.alert(err.message); });
    });
  });

  // 双击标签文字改名
  function startRename(span) {
    var chip = span.closest(".chip");
    var box = chip.parentNode;
    var fixedStatus = box.getAttribute("data-kind") === "status" &&
      chip.getAttribute("data-custom") !== "1";
    if (fixedStatus) return; // 略懂 / 已懂 / 易错 是三档固定值，不给改名
    var custom = chip.getAttribute("data-saved") !== "1";
    var url = span.getAttribute("data-rename-url");
    if (!custom && !url) return;
    var old = span.textContent.trim();
    var input = document.createElement("input");
    input.className = "chip-rename-input";
    input.value = old;
    input.maxLength = chip.parentNode.getAttribute("data-kind") === "status" ? 12 : 30;
    span.replaceWith(input);
    input.focus();
    input.select();

    var done = false;
    function restore() {
      var back = makeText(old, url);
      if (input.parentNode) input.replaceWith(back);
    }
    function commit() {
      if (done) return;
      done = true;
      var value = input.value.trim();
      if (!value || value === old) { restore(); return; }
      if (custom) {
        var checkbox = chip.querySelector("input");
        if (checkbox) checkbox.value = value;
        chip.setAttribute("data-name", value);
        input.replaceWith(makeText(value, url));
        return;
      }
      fetch(url, {
        method: "POST",
        headers: {
          "X-CSRFToken": token,
          "X-Requested-With": "fetch",
          "Content-Type": "application/x-www-form-urlencoded"
        },
        body: "name=" + encodeURIComponent(value)
      })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (!data.ok) throw new Error(data.error || "改名失败");
          chip.setAttribute("data-name", data.name);
          input.replaceWith(makeText(data.name, url));
        })
        .catch(function (err) {
          restore();
          window.alert(err.message);
        });
    }

    input.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") { ev.preventDefault(); commit(); }
      if (ev.key === "Escape") { done = true; restore(); }
    });
    input.addEventListener("blur", commit);
  }

  document.addEventListener("dblclick", function (e) {
    var span = e.target.closest(".chip-text");
    if (!span) return;
    e.preventDefault();
    startRename(span);
  });
})();

/* ---------------------------------------------------------------- 管理后台 · 资料录入逐层页：新建弹层 + 单击进下一层 + 双击改名 + 学科左滑删除 */
(function () {
  var renamables = document.querySelectorAll("[data-lib-rename]");
  var subjCards = document.querySelectorAll(".lib-subj-swipe");
  if (!renamables.length && !subjCards.length) return;

  /* 学科列表：点长条进学科；左滑后点一下先收起，不跳转 */
  Array.prototype.forEach.call(subjCards, function (card) {
    var inner = card.querySelector(".swipe-inner");
    if (!inner) return;
    var startX = 0, startY = 0, dragged = false, down = false;
    inner.addEventListener("pointerdown", function (e) {
      if (e.target.closest(".row-go")) return;
      down = true;
      dragged = false;
      startX = e.clientX;
      startY = e.clientY;
    });
    inner.addEventListener("pointermove", function (e) {
      if (!down) return;
      if (Math.abs(e.clientX - startX) > 6 || Math.abs(e.clientY - startY) > 6) dragged = true;
    });
    inner.addEventListener("pointerup", function () { down = false; });
    inner.addEventListener("pointercancel", function () { down = false; dragged = false; });
    inner.addEventListener("click", function (e) {
      if (e.target.closest(".row-go")) return;
      if (dragged) { dragged = false; return; }
      if (card.classList.contains("is-swiped")) { card.classList.remove("is-swiped"); return; }
      var href = inner.getAttribute("data-href");
      if (href) window.location.href = href;
    });
    inner.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        var href = inner.getAttribute("data-href");
        if (href) window.location.href = href;
      }
    });
  });

  if (!renamables.length) return;

  function csrfToken() {
    var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    if (m) return decodeURIComponent(m[1]);
    var input = document.querySelector("input[name=csrfmiddlewaretoken]");
    return input ? input.value : "";
  }

  /* 创建弹层：右上角「＋」打开；点背景 / 取消 / Esc 关闭 */
  var dlg = document.getElementById("dlg-lib-create");
  if (dlg) {
    Array.prototype.forEach.call(document.querySelectorAll("[data-lib-open]"), function (btn) {
      btn.addEventListener("click", function () {
        dlg.hidden = false;
        var first = dlg.querySelector("input[type=text]");
        if (first) window.setTimeout(function () { first.focus(); }, 60);
      });
    });
    dlg.addEventListener("click", function (e) {
      if (e.target === dlg || e.target.closest("[data-close]")) dlg.hidden = true;
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && !dlg.hidden) dlg.hidden = true;
    });
  }

  /* 单击整行进下一层；双击标题改名时不跳走 */
  var clickTimer = null;
  Array.prototype.forEach.call(document.querySelectorAll(".lib-main[data-href]"), function (main) {
    main.addEventListener("click", function (e) {
      if (e.target.closest("[data-lib-rename-input]")) return;
      if (clickTimer) {
        window.clearTimeout(clickTimer);
        clickTimer = null;
        return;
      }
      clickTimer = window.setTimeout(function () {
        clickTimer = null;
        window.location.href = main.getAttribute("data-href");
      }, 230);
    });
    main.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        window.location.href = main.getAttribute("data-href");
      }
    });
  });

  var options = {};
  var optEl = document.getElementById("lib-rename-options");
  if (optEl) {
    try { options = JSON.parse(optEl.textContent) || {}; } catch (e) { options = {}; }
  }

  function startRename(el) {
    if (el.getAttribute("data-lib-renaming") === "1") return;
    el.setAttribute("data-lib-renaming", "1");
    var url = el.getAttribute("data-lib-rename-url");
    var kind = el.getAttribute("data-rename-kind") || "text";
    var old = (el.getAttribute("data-rename-value") || el.textContent).trim();
    var extra = el.getAttribute("data-rename-extra") || "";
    var inTitle = !!el.closest(".appbar-title");
    var control;
    if (kind === "grade" || kind === "version") {
      control = document.createElement("select");
      var list = options[kind] || [];
      list.forEach(function (pair) {
        if (kind === "version" && pair[0] === "renjiao" && old !== "renjiao") return;
        var opt = document.createElement("option");
        opt.value = pair[0];
        opt.textContent = pair[1];
        if (pair[0] === old) opt.selected = true;
        control.appendChild(opt);
      });
    } else {
      control = document.createElement("input");
      control.type = "text";
      control.maxLength = 60;
      control.value = old;
    }
    control.className = (control.tagName === "SELECT" ? "lib-rename-select" : "lib-rename-input") + (inTitle ? " is-title" : "");
    control.setAttribute("data-lib-rename-input", "1");
    control.setAttribute("aria-label", "修改名称");
    el.style.display = "none";
    el.parentNode.insertBefore(control, el.nextSibling);
    control.focus();
    if (control.select) control.select();

    var done = false;
    function restore() {
      el.style.display = "";
      el.removeAttribute("data-lib-renaming");
      if (control.parentNode) control.parentNode.removeChild(control);
    }
    function commit() {
      if (done) return;
      var value = (control.value || "").trim();
      if (!value || value === old) { done = true; restore(); return; }
      done = true;
      var body = (extra ? extra + "&" : "") + "name=" + encodeURIComponent(value);
      fetch(url, {
        method: "POST",
        headers: {
          "X-CSRFToken": csrfToken(),
          "Content-Type": "application/x-www-form-urlencoded"
        },
        body: body
      })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (!data.ok) throw new Error(data.error || "改名失败");
          if (data.url) { window.location.href = data.url; return; }
          el.textContent = data.name;
          el.setAttribute("data-rename-value", data.name);
          el.setAttribute("title", "双击改名");
          el.style.display = "";
          el.removeAttribute("data-lib-renaming");
          if (control.parentNode) control.parentNode.removeChild(control);
        })
        .catch(function (err) {
          restore();
          window.alert(err.message || "改名失败");
        });
    }
    if (control.tagName === "SELECT") {
      control.addEventListener("change", commit);
      control.addEventListener("blur", commit);
    } else {
      control.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter") { ev.preventDefault(); commit(); }
        if (ev.key === "Escape") { done = true; restore(); }
      });
      control.addEventListener("blur", commit);
    }
  }

  Array.prototype.forEach.call(renamables, function (el) {
    el.addEventListener("dblclick", function (e) {
      e.preventDefault();
      e.stopPropagation();
      if (clickTimer) { window.clearTimeout(clickTimer); clickTimer = null; }
      startRename(el);
    });
  });
})();
