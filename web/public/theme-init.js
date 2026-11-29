(function () {
  var theme = 'dark';
  try {
    var saved = window.localStorage.getItem('mie.theme');
    if (saved === 'light' || saved === 'dark') {
      theme = saved;
    }
  } catch (_) {
    theme = 'dark';
  }
  document.documentElement.dataset.theme = theme;
  var meta = document.querySelector('meta[name="theme-color"]');
  if (meta) {
    meta.setAttribute('content', theme === 'light' ? '#FAF9F5' : '#0E1117');
  }
})();
