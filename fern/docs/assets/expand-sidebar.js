(function () {
  var NEAR = "800px 0px";
  var RETRY_MS = 1000;
  var seenOpen = new Set();
  var clickedAt = new Map();
  var near = new Set();
  var watched = new WeakSet();
  var timer = null;

  function folderId(folder) {
    var list = folder && folder.querySelector(":scope > [data-node-id]");
    return list ? list.getAttribute("data-node-id") : null;
  }

  var inView = new IntersectionObserver(
    function (entries) {
      for (var i = 0; i < entries.length; i++) {
        if (entries[i].isIntersecting) near.add(entries[i].target);
        else near.delete(entries[i].target);
      }
      schedule(0);
    },
    { rootMargin: NEAR },
  );

  function tick() {
    timer = null;
    var open = document.querySelectorAll('[data-fern-collapse="true"][data-state="open"]');
    for (var i = 0; i < open.length; i++) {
      var openId = folderId(open[i]);
      if (openId) seenOpen.add(openId);
    }

    var toggles = document.querySelectorAll('[data-fern-collapse="true"] > button');
    for (var j = 0; j < toggles.length; j++) {
      if (!watched.has(toggles[j])) {
        watched.add(toggles[j]);
        inView.observe(toggles[j]);
      }
    }

    var now = Date.now();
    var waiting = false;
    near.forEach(function (button) {
      var folder = button.parentElement;
      var id = folderId(folder);
      // Gone from the page, or opened once already (if it is closed now, the reader closed it).
      if (!button.isConnected || !id || seenOpen.has(id)) {
        near.delete(button);
        return;
      }
      if (folder.getAttribute("data-state") !== "closed") return;
      var last = clickedAt.get(id);
      if (last === undefined || now - last >= RETRY_MS) {
        clickedAt.set(id, now);
        button.click();
      }
      waiting = true;
    });
    if (waiting) schedule(RETRY_MS);
  }

  function schedule(delay) {
    if (timer === null) timer = window.setTimeout(tick, delay);
  }

  new MutationObserver(function () {
    schedule(50);
  }).observe(document.documentElement, {
    subtree: true,
    childList: true,
    attributes: true,
    attributeFilter: ["data-state"],
  });
  schedule(0);
})();
