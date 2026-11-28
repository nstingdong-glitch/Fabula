/* Minimal local presentation seam. No settings page, storage, fetch or AI calls. */
(() => {
  'use strict';
  const root = document.documentElement;
  const allowed = new Set(['bg','sidebar','panel','input','text','muted','border','hover','accent','user',
    'console-bg','console-text','console-muted','console-panel','console-glass','console-border',
    'font','radius','card-radius','shadow','surface','ink','accent-hover'].map(x => '--theme-' + x));
  const defaults = Object.freeze({ brand: '/ui/claude-icon.png', portrait: '/ui/claude-icon.png' });
  const id = value => typeof value === 'string' && /^[a-zA-Z0-9_-]{1,64}$/.test(value);
  function asset(value, fallback) {
    return typeof value === 'string' && /^\/ui\/(?:[a-zA-Z0-9_-]+\/)*[a-zA-Z0-9_.-]+\.(?:png|jpg|jpeg|webp|gif|svg)$/.test(value)
      && !value.includes('..') ? value : fallback;
  }
  function applyTheme(value = {}) {
    for (const name of allowed) root.style.removeProperty(name);
    root.dataset.themeId = id(value.id) ? value.id : 'default';
    const labels = {'warm-claude':'Claude 暖橙', 'gpt-glass':'GPT 玻璃主题', 'deepseek-life':'DeepSeek 生活主题'};
    document.querySelectorAll('.ah-theme-label').forEach(node => {
      node.textContent = labels[root.dataset.themeId] || 'Fabula 外观';
    });
    const brands = {'gpt-glass':'/ui/gpt-avatar.png', 'deepseek-life':'/ui/deepseek_whale_mark.png'};
    resource('brand', brands[root.dataset.themeId]);
    queueMicrotask(()=>document.dispatchEvent(new Event('fabula-theme-applied')));
    for (const [name, val] of Object.entries(value.variables || {})) {
      if (allowed.has(name) && typeof val === 'string' && val.length <= 240
          && !/[;{}<>\\]|url\s*\(|expression\s*\(|@import/i.test(val)) root.style.setProperty(name, val);
    }
  }
  function resource(name, value) {
    const fallback = defaults[name];
    document.querySelectorAll('[data-appearance-' + name + ']').forEach(image => {
      image.onerror = () => { image.onerror = null; image.src = fallback; };
      image.src = asset(value, fallback);
    });
  }
  function applyCharacter(value = {}) {
    root.dataset.characterId = id(value.id) ? value.id : 'default';
    resource('portrait', value.portrait);
    if((!value.id || value.id==='claude') && window.chrome?.webview)
      window.chrome.webview.postMessage('fabula-theme:claude');
  }
  window.TulpaAppearance = Object.freeze({ applyTheme, applyCharacter,
    applyBrand: value => resource('brand', value), defaults,
    reset: () => { applyTheme(); applyCharacter(); resource('brand'); } });
  window.TulpaAppearance.reset();
})();
