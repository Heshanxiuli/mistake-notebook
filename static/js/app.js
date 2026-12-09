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

  // ---------------------------------------------------------------- 我的：展开编辑资料
  var editPanel = document.getElementById("edit");
  Array.prototype.forEach.call(document.querySelectorAll("[data-open-edit]"), function (link) {
    link.addEventListener("click", function () {
      if (editPanel) editPanel.open = true;
    });
  });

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
    more.innerHTML =
      '<span class="more-ico"><svg class="ico"><use href="#i-down"/></svg></span>' +
      (open ? "收起" : "更多错题（" + count + "）");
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
