/* 主页样式：算出这台设备打开小家时先看哪一页。
   手机（App 外壳与手机浏览器）默认手账主页，电脑默认原来的主页；
   在设置里手动选过，就以这台设备存的选择为准。
   移动端判定沿用 chat.js 里已有的两条规则，不另造判断。 */
(function () {
  var KEY = 'aion_home_style_v1';

  function isMobileDevice() {
    var ua = navigator.userAgent || '';
    return ua.indexOf('AionChatApp') !== -1 || /Android|iPhone|iPad/i.test(ua);
  }

  function readStored() {
    try {
      var value = localStorage.getItem(KEY);
      return value === 'journal' || value === 'classic' ? value : '';
    } catch (e) {
      return '';
    }
  }

  function resolve() {
    var stored = readStored();
    if (stored) return stored;
    return isMobileDevice() ? 'journal' : 'classic';
  }

  function save(style) {
    try { localStorage.setItem(KEY, style === 'journal' ? 'journal' : 'classic'); } catch (e) {}
  }

  window.AION_HOME_STYLE = {
    key: KEY,
    isMobileDevice: isMobileDevice,
    readStored: readStored,
    resolve: resolve,
    save: save
  };
})();
