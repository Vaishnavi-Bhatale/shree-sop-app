// SHREE SOP - small helpers (no inline scripts, so the strict Content-Security-Policy holds)
(function () {
  // confirm dialogs: <form data-confirm="Are you sure?">
  document.addEventListener("submit", function (e) {
    var msg = e.target.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) e.preventDefault();
  });

  // dynamic rows for steps and quiz questions on the SOP form
  function renumber(box) {
    var rows = box.querySelectorAll(".brow");
    rows.forEach(function (row, i) {
      var n = row.querySelector(".num");
      if (n) n.textContent = i + 1;
      row.querySelectorAll("input[data-idx]").forEach(function (inp) {
        if (inp.type === "checkbox") inp.value = i;           // step_critical / step_photo carry the row index
        if (inp.type === "radio") inp.name = "q_correct_" + i; // quiz correct-answer group per row
      });
    });
  }
  document.querySelectorAll(".builder").forEach(function (box) {
    var tpl = document.getElementById(box.getAttribute("data-template"));
    var holder = box.querySelector(".rows");
    box.querySelector(".add").addEventListener("click", function () {
      holder.appendChild(tpl.content.cloneNode(true));
      renumber(holder);
      var last = holder.lastElementChild;
      var f = last && last.querySelector("textarea,input[type=text]");
      if (f) f.focus();
    });
    holder.addEventListener("click", function (e) {
      var b = e.target.closest(".del");
      if (!b) return;
      b.closest(".brow").remove();
      renumber(holder);
    });
    var form = box.closest("form");
    form.addEventListener("submit", function () { renumber(holder); });
    renumber(holder);
  });
})();
