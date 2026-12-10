// Runs before first paint: picks the theme stylesheet and font size, so there is no flash.
(function () {
  try {
    var prefs = JSON.parse(localStorage.getItem('halcyon.prefs') || '{}');
    var themes = JSON.parse(localStorage.getItem('halcyon.themes') || '[]');
    var choice = prefs.theme || localStorage.getItem('halcyon.defaultTheme') || 'auto';
    var link = document.getElementById('theme');
    // "auto" (Match system) uses the person's light and dark themes, else the admin's pair.
    window.halcyonThemeUrl = function (id, light, dark) {
      if (!id || id === 'auto') {
        var night = window.matchMedia('(prefers-color-scheme: dark)').matches;
        id = night ? (dark || prefs.theme_dark || localStorage.getItem('halcyon.defaultDark') || 'dark')
          : (light || prefs.theme_light || localStorage.getItem('halcyon.defaultLight') || 'light');
      }
      for (var i = 0; i < themes.length; i++) if (themes[i].id === id) return themes[i].url;
      return '/static/themes/' + id + '.css';
    };
    if (link) link.href = window.halcyonThemeUrl(choice);
    var root = document.documentElement;
    if (prefs.font_scale) root.style.setProperty('--font-scale', prefs.font_scale);
  } catch (e) { /* first visit: defaults are fine */ }
})();
