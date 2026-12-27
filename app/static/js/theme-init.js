/* Runs synchronously in <head> before first paint to apply the saved theme. */
(function () {
  var preference = 'light';
  try { preference = localStorage.getItem('biznova.theme') || 'light'; } catch (_) {}
  if (!['light', 'dark', 'system'].includes(preference)) preference = 'light';
  document.documentElement.dataset.themePreference = preference;
  document.documentElement.dataset.theme = preference === 'system'
    ? (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')
    : preference;
  document.documentElement.classList.add('js');
}());
