// Runs before first paint: picks the theme stylesheet and font size, so there is no flash.
(function () {
  try {
    // Settings saved under FukuMail's old name, Halcyon, move to the new keys (see legacy.js).
    for (var i = localStorage.length - 1; i >= 0; i--) {
      var k = localStorage.key(i);
      if (k && k.indexOf('halcyon.') === 0) {
        var nk = 'fukumail.' + k.slice(8);
        if (localStorage.getItem(nk) === null) localStorage.setItem(nk, localStorage.getItem(k));
        localStorage.removeItem(k);
      }
    }
    var prefs = JSON.parse(localStorage.getItem('fukumail.prefs') || '{}');
    var themes = JSON.parse(localStorage.getItem('fukumail.themes') || '[]');
    var choice = prefs.theme || localStorage.getItem('fukumail.defaultTheme') || 'auto';
    var link = document.getElementById('theme');
    // "auto" (Match system) uses the person's light and dark themes, else the admin's pair.
    window.fukumailThemeUrl = function (id, light, dark) {
      if (!id || id === 'auto') {
        var night = window.matchMedia('(prefers-color-scheme: dark)').matches;
        id = night ? (dark || prefs.theme_dark || localStorage.getItem('fukumail.defaultDark') || 'dark')
          : (light || prefs.theme_light || localStorage.getItem('fukumail.defaultLight') || 'light');
      }
      for (var i = 0; i < themes.length; i++) if (themes[i].id === id) return themes[i].url;
      return '/static/themes/' + id + '.css';
    };
    if (link) link.href = window.fukumailThemeUrl(choice);
    var root = document.documentElement;
    if (prefs.font_scale) root.style.setProperty('--font-scale', prefs.font_scale);
  } catch (e) { /* first visit: defaults are fine */ }
})();
