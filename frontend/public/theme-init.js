// 首屏前同步设置主题，避免闪烁；须与 Preferences.tsx 的默认值一致。
(function () {
  var theme = 'light';
  try {
    var saved = localStorage.getItem('jg.theme');
    if (saved === 'dark') theme = 'dark';
    else if (saved === 'system' && window.matchMedia('(prefers-color-scheme: dark)').matches) theme = 'dark';
  } catch (e) { /* 存储被禁用时保持浅色 */ }
  document.documentElement.dataset.theme = theme;
})();
