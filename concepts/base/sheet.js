/* 小家 · 概念稿 共享时间逻辑
   - 默认跟随真实时间；也可用地址参数 ?h=22.78 指定小时（截图用）
   - 写入三个 CSS 变量：--t 小时、--night 昼夜（0–1）、--tide 潮位（0–1，23 点满潮、11 点退潮）
   - 所有 [data-clock] 元素显示当前时间 */
(function () {
  function pad(n) { return (n < 10 ? '0' : '') + n; }

  function nightOf(h) {
    if (h < 5 || h >= 20) return 1;
    if (h >= 7 && h < 17) return 0;
    if (h < 7) return 1 - (h - 5) / 2;
    return (h - 17) / 3;
  }

  function tideOf(h) {
    /* 一日一潮：23 点满潮，11 点退潮 */
    return 0.5 + 0.5 * Math.cos((h - 23) / 24 * 2 * Math.PI);
  }

  function apply(h) {
    var root = document.documentElement.style;
    root.setProperty('--t', h.toFixed(3));
    root.setProperty('--night', nightOf(h).toFixed(3));
    root.setProperty('--tide', tideOf(h).toFixed(3));
    var hh = Math.floor(h);
    var mm = Math.floor((h - hh) * 60);
    var txt = pad(hh) + ':' + pad(mm);
    document.querySelectorAll('[data-clock]').forEach(function (el) { el.textContent = txt; });
    var out = document.getElementById('hour-out');
    if (out) out.textContent = txt;
  }

  var q = new URLSearchParams(location.search);
  var now = new Date();
  var real = now.getHours() + now.getMinutes() / 60;
  var h = q.has('h') ? parseFloat(q.get('h')) : real;

  var range = document.getElementById('hour');
  if (range) {
    range.value = h;
    range.addEventListener('input', function () { apply(parseFloat(range.value)); });
  }
  apply(h);
  window.__setHour = apply;
})();
