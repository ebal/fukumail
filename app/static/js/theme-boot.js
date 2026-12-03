// Runs before first paint: picks the theme stylesheet and font size, so there is no flash.
(function () {
  try {
    var prefs = JSON.parse(localStorage.getItem('halcyon.prefs') || '{}');
    var themes = JSON.parse(localStorage.getItem('halcyon.themes') || '[]');
    var choice = prefs.theme || localStorage.getItem('halcyon.defaultTheme') || 'auto';
    var link = document.getElementById('theme');
    window.halcyonThemeUrl = function (id) {
      if (!id || id === 'auto') {
        return window.matchMedia('(prefers-color-scheme: dark)').matches
          ? '/static/themes/dark.css' : '/static/themes/light.css';
      }
      for (var i = 0; i < themes.length; i++) if (themes[i].id === id) return themes[i].url;
      return '/static/themes/' + id + '.css';
    };
    if (link) link.href = window.halcyonThemeUrl(choice);
    var root = document.documentElement;
    if (prefs.font_scale) root.style.setProperty('--font-scale', prefs.font_scale);
  } catch (e) { /* first visit: defaults are fine */ }
})();
