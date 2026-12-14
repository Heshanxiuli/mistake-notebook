/* ---------------------------------------------------------------- 拍照 → 框选 → 确认 */
(function () {
  var root = document.getElementById("capture-screen");
  if (!root) return;

  var stage = document.getElementById("cam-stage");
  var video = document.getElementById("cam-video");
  var photo = document.getElementById("cam-photo");
  var grid = document.getElementById("cam-grid");
  var hint = document.getElementById("cam-hint");
  var warn = document.getElementById("cam-warn");
  var cropBox = document.getElementById("crop-box");
  var camBar = document.getElementById("cam-bar");
  var cropBar = document.getElementById("crop-bar");
  var tip = document.getElementById("capture-tip");
  var shutter = document.getElementById("btn-shutter");
  var album = document.getElementById("album-input");
  var retake = document.getElementById("btn-retake");
  var rotate = document.getElementById("btn-rotate");
  var confirmBtn = document.getElementById("btn-confirm");

  var uploadUrl = root.getAttribute("data-upload-url");
  var nextUrl = root.getAttribute("data-next-url") || "/mistakes/new/";
  var stream = null;
  var natural = { w: 0, h: 0 };
  var box = { x: 0, y: 0, w: 0, h: 0 };
  var drag = null;

  function csrfToken() {
    var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : "";
  }

  function stopStream() {
    if (!stream) return;
    stream.getTracks().forEach(function (t) { t.stop(); });
    stream = null;
  }

  function startCamera() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      warn.hidden = false;
      shutter.disabled = true;
      return;
    }
    navigator.mediaDevices
      .getUserMedia({ video: { facingMode: { ideal: "environment" }, width: { ideal: 1920 } } })
      .then(function (s) {
        stream = s;
        video.srcObject = s;
        warn.hidden = true;
      })
      .catch(function () {
        warn.hidden = false;
        shutter.disabled = true;
      });
  }

  function imageRect() {
    var s = stage.getBoundingClientRect();
    var i = photo.getBoundingClientRect();
    return { left: i.left - s.left, top: i.top - s.top, width: i.width, height: i.height };
  }

  function clampBox() {
    var r = imageRect();
    box.w = Math.max(40, Math.min(box.w, r.width));
    box.h = Math.max(40, Math.min(box.h, r.height));
    box.x = Math.max(0, Math.min(box.x, r.width - box.w));
    box.y = Math.max(0, Math.min(box.y, r.height - box.h));
    var r2 = imageRect();
    cropBox.style.left = (r2.left + box.x) + "px";
    cropBox.style.top = (r2.top + box.y) + "px";
    cropBox.style.width = box.w + "px";
    cropBox.style.height = box.h + "px";
  }

  function resetBox() {
    var r = imageRect();
    box.w = Math.round(r.width * 0.84);
    box.h = Math.round(r.height * 0.4);
    box.x = Math.round((r.width - box.w) / 2);
    box.y = Math.round((r.height - box.h) / 2);
    clampBox();
  }

  function enterCrop() {
    video.hidden = true;
    stopStream();
    photo.hidden = false;
    grid.hidden = true;
    hint.hidden = true;
    warn.hidden = true;
    cropBox.hidden = false;
    camBar.hidden = true;
    cropBar.hidden = false;
    tip.textContent = "只选一道题，分类更精准";
    requestAnimationFrame(function () {
      natural = { w: photo.naturalWidth, h: photo.naturalHeight };
      resetBox();
    });
  }

  function loadShot(src) {
    photo.onload = function () {
      photo.onload = null;
      enterCrop();
    };
    photo.src = src;
  }

  /* 拍照：把当前取景画面画进 canvas 当照片 */
  shutter.addEventListener("click", function () {
    if (!video.videoWidth) {
      album.click();
      return;
    }
    var c = document.createElement("canvas");
    c.width = video.videoWidth;
    c.height = video.videoHeight;
    c.getContext("2d").drawImage(video, 0, 0);
    loadShot(c.toDataURL("image/png"));
  });

  album.addEventListener("change", function () {
    var f = album.files && album.files[0];
    if (!f) return;
    var reader = new FileReader();
    reader.onload = function () { loadShot(reader.result); };
    reader.readAsDataURL(f);
    album.value = "";
  });

  /* 重拍：回到取景状态 */
  retake.addEventListener("click", function () {
    cropBox.hidden = true;
    photo.hidden = true;
    photo.removeAttribute("src");
    grid.hidden = false;
    hint.hidden = false;
    camBar.hidden = false;
    cropBar.hidden = true;
    tip.textContent = "只选一道题，分类更精准";
    startCamera();
  });

  /* 右转：把当前照片整体转 90°，框选区域回到默认位置 */
  rotate.addEventListener("click", function () {
    if (!photo.src) return;
    var img = new Image();
    img.onload = function () {
      var c = document.createElement("canvas");
      c.width = img.naturalHeight;
      c.height = img.naturalWidth;
      var ctx = c.getContext("2d");
      ctx.translate(c.width, 0);
      ctx.rotate(Math.PI / 2);
      ctx.drawImage(img, 0, 0);
      photo.onload = function () {
        photo.onload = null;
        natural = { w: photo.naturalWidth, h: photo.naturalHeight };
        requestAnimationFrame(resetBox);
      };
      photo.src = c.toDataURL("image/png");
    };
    img.src = photo.src;
  });

  /* 拖动框 / 拖四角 */
  cropBox.addEventListener("pointerdown", function (e) {
    var handle = e.target.closest("[data-handle]");
    var r = imageRect();
    drag = {
      mode: handle ? handle.getAttribute("data-handle") : "move",
      startX: e.clientX,
      startY: e.clientY,
      box: { x: box.x, y: box.y, w: box.w, h: box.h },
      rect: r,
    };
    cropBox.setPointerCapture(e.pointerId);
    e.preventDefault();
  });

  cropBox.addEventListener("pointermove", function (e) {
    if (!drag) return;
    var dx = e.clientX - drag.startX;
    var dy = e.clientY - drag.startY;
    var b = drag.box;
    var min = 44;
    if (drag.mode === "move") {
      box.x = b.x + dx;
      box.y = b.y + dy;
    } else {
      var left = b.x;
      var top = b.y;
      var right = b.x + b.w;
      var bottom = b.y + b.h;
      if (drag.mode.indexOf("w") >= 0) left = Math.min(b.x + dx, right - min);
      if (drag.mode.indexOf("e") >= 0) right = Math.max(b.x + b.w + dx, left + min);
      if (drag.mode.indexOf("n") >= 0) top = Math.min(b.y + dy, bottom - min);
      if (drag.mode.indexOf("s") >= 0) bottom = Math.max(b.y + b.h + dy, top + min);
      box.x = left;
      box.y = top;
      box.w = right - left;
      box.h = bottom - top;
    }
    clampBox();
    e.preventDefault();
  });

  function endDrag(e) {
    if (!drag) return;
    drag = null;
    try { cropBox.releasePointerCapture(e.pointerId); } catch (err) {}
  }
  cropBox.addEventListener("pointerup", endDrag);
  cropBox.addEventListener("pointercancel", endDrag);

  /* 确认：按框选区域裁图 → 上传 → 问一句「提取文字 / 清晰图片」 */
  var sheet = document.getElementById("crop-actions");
  var extractBtn = document.getElementById("btn-extract");
  var clearBtn = document.getElementById("btn-clear");
  var appendMode = root.getAttribute("data-append") === "1";
  var ocrBase = root.getAttribute("data-ocr-base") || "/mistakes/new/";
  var enhanceBase = root.getAttribute("data-enhance-base") || "/mistakes/new/enhance/";
  var cropKey = "";

  function joinUrl(base, query) {
    return base + (base.indexOf("?") >= 0 ? "&" : "?") + query;
  }

  confirmBtn.addEventListener("click", function () {
    if (!natural.w) return;
    var r = imageRect();
    var scale = natural.w / r.width;
    var sx = Math.round(box.x * scale);
    var sy = Math.round(box.y * scale);
    var sw = Math.round(box.w * scale);
    var sh = Math.round(box.h * scale);
    var c = document.createElement("canvas");
    c.width = sw;
    c.height = sh;
    c.getContext("2d").drawImage(photo, sx, sy, sw, sh, 0, 0, sw, sh);

    confirmBtn.disabled = true;
    c.toBlob(function (blob) {
      var fd = new FormData();
      fd.append("image", blob, "crop.png");
      if (appendMode) fd.append("append", "1");
      fetch(uploadUrl, {
        method: "POST",
        headers: { "X-CSRFToken": csrfToken() },
        body: fd,
        credentials: "same-origin",
      })
        .then(function (res) { return res.json(); })
        .then(function (data) {
          confirmBtn.disabled = false;
          if (!data.ok) throw new Error(data.error || "上传失败");
          cropKey = data.key;
          if (appendMode) {
            // 加补充图：不用再选，直接回录入页
            location.href = nextUrl;
            return;
          }
          sheet.hidden = false;
        })
        .catch(function (err) {
          confirmBtn.disabled = false;
          window.alert(err.message);
        });
    }, "image/png");
  });

  extractBtn.addEventListener("click", function () {
    if (!cropKey) return;
    location.href = joinUrl(nextUrl, "ocr=" + encodeURIComponent(cropKey));
  });

  clearBtn.addEventListener("click", function () {
    if (!cropKey) return;
    location.href = enhanceBase + encodeURIComponent(cropKey) + "/";
  });

  Array.prototype.forEach.call(sheet.querySelectorAll("[data-close]"), function (btn) {
    btn.addEventListener("click", function () {
      sheet.hidden = true;
    });
  });

  window.addEventListener("resize", function () {
    if (!cropBox.hidden && natural.w) clampBox();
  });

  startCamera();
})();
