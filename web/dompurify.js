'use strict';
/* Local zero-dependency DOMPurify-compatible strict allowlist HTML sanitizer.
 * Parses untrusted HTML in an inert DOMParser document and reconstructs only
 * allowlisted elements/attributes into a fresh DocumentFragment (never via
 * innerHTML), stripping script/iframe/svg/math/on* handlers and dangerous URLs.
 */
((global) => {
  const DEFAULT_ALLOWED_TAGS = new Set([
    'div', 'p', 'span', 'b', 'strong', 'i', 'em', 'u', 's', 'small', 'sub', 'sup', 'mark',
    'br', 'hr', 'pre', 'code', 'blockquote', 'details', 'summary', 'figure', 'figcaption',
    'img', 'a', 'button', 'ul', 'ol', 'li', 'dl', 'dt', 'dd',
    'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'caption',
    'section', 'article', 'header', 'footer', 'nav', 'aside',
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'time', 'kbd', 'abbr',
  ]);

  const HARD_FORBIDDEN_TAGS = new Set([
    'script', 'iframe', 'frame', 'frameset', 'object', 'embed', 'applet',
    'svg', 'math', 'style', 'link', 'meta', 'base', 'template', 'noscript',
    'form', 'input', 'textarea', 'select', 'option', 'head', 'title',
    'xmp', 'noembed', 'noframes', 'plaintext', 'portal',
  ]);

  const GLOBAL_ALLOWED_ATTRS = new Set(['class', 'title', 'role', 'dir', 'lang', 'tabindex', 'hidden', 'style']);
  const TAG_ALLOWED_ATTRS = {
    a: new Set(['href', 'target', 'rel']),
    img: new Set(['src', 'alt', 'loading', 'width', 'height']),
    button: new Set(['type', 'disabled']),
    details: new Set(['open']),
    td: new Set(['colspan', 'rowspan']),
    th: new Set(['colspan', 'rowspan', 'scope']),
    time: new Set(['datetime']),
  };

  const SAFE_STYLE_PROPS = new Set([
    'margin', 'margin-top', 'margin-bottom', 'margin-left', 'margin-right',
    'padding', 'white-space', 'overflow', 'overflow-wrap', 'word-break',
    'font', 'font-weight', 'font-size', 'max-width', 'max-height',
    'width', 'height', 'object-fit', 'text-align', 'display',
  ]);

  const DANGEROUS_STYLE_RE = /(?:url\s*\(|expression\s*\(|javascript:|vbscript:|behavior:|moz-binding|@import|\/\*|\\|[<>])/i;
  const SAFE_DATA_ATTR_RE = /^data-[a-z0-9-]+$/;
  const SAFE_ARIA_ATTR_RE = /^aria-[a-z-]+$/;

  function isSafeUrl(raw, allowMailto) {
    if (typeof raw !== 'string') return false;
    const trimmed = raw.trim();
    if (!trimmed) return false;
    // Strip ASCII control characters and whitespace to defeat "java\tscript:" obfuscation.
    const compact = trimmed.replace(/[\u0000-\u0020\u007f]+/g, '');
    if (!compact) return false;
    if (compact.startsWith('//')) return false;
    if (compact.startsWith('/') || compact.startsWith('./') || compact.startsWith('../') || compact.startsWith('?') || compact.startsWith('#')) {
      return true;
    }
    const colon = compact.indexOf(':');
    if (colon === -1) return true;
    const scheme = compact.slice(0, colon + 1).toLowerCase();
    if (scheme === 'http:' || scheme === 'https:') return true;
    if (allowMailto && scheme === 'mailto:') return true;
    return false;
  }

  function sanitizeStyle(raw) {
    if (typeof raw !== 'string' || !raw.trim() || DANGEROUS_STYLE_RE.test(raw)) return '';
    const kept = [];
    for (const part of raw.split(';')) {
      const idx = part.indexOf(':');
      if (idx <= 0) continue;
      const prop = part.slice(0, idx).trim().toLowerCase();
      const val = part.slice(idx + 1).trim();
      if (!SAFE_STYLE_PROPS.has(prop) || !val || DANGEROUS_STYLE_RE.test(val)) continue;
      kept.push(`${prop}:${val}`);
    }
    return kept.join(';');
  }

  function sanitizeToFragment(dirty, config = {}) {
    const doc = global.document;
    const fragment = doc.createDocumentFragment();
    if (dirty === null || dirty === undefined || dirty === '') return fragment;

    const allowedTags = Array.isArray(config.ALLOWED_TAGS)
      ? new Set(config.ALLOWED_TAGS.map((t) => String(t).toLowerCase()).filter((t) => !HARD_FORBIDDEN_TAGS.has(t)))
      : DEFAULT_ALLOWED_TAGS;
    const forbiddenTags = Array.isArray(config.FORBID_TAGS)
      ? new Set([...HARD_FORBIDDEN_TAGS, ...config.FORBID_TAGS.map((t) => String(t).toLowerCase())])
      : HARD_FORBIDDEN_TAGS;
    const customAllowedAttrs = Array.isArray(config.ALLOWED_ATTR)
      ? new Set(config.ALLOWED_ATTR.map((a) => String(a).toLowerCase()).filter((a) => !a.startsWith('on')))
      : null;
    const forbiddenAttrs = Array.isArray(config.FORBID_ATTR)
      ? new Set(config.FORBID_ATTR.map((a) => String(a).toLowerCase()))
      : new Set();
    const allowData = config.ALLOW_DATA_ATTR !== false;
    const allowAria = config.ALLOW_ARIA_ATTR !== false;

    const parsed = new global.DOMParser().parseFromString(String(dirty), 'text/html');

    function cloneChildren(sourceParent, targetParent) {
      for (const child of sourceParent.childNodes) {
        if (child.nodeType === 3) {
          targetParent.appendChild(doc.createTextNode(child.nodeValue || ''));
          continue;
        }
        if (child.nodeType !== 1) continue;
        const tag = child.tagName.toLowerCase();
        if (forbiddenTags.has(tag) || !allowedTags.has(tag)) {
          // Drop disallowed/dangerous elements together with their subtree.
          continue;
        }
        const cleanEl = doc.createElement(tag);
        const tagAttrs = TAG_ALLOWED_ATTRS[tag];
        for (const attr of child.attributes) {
          const name = attr.name.toLowerCase();
          const value = attr.value;
          if (name.startsWith('on') || forbiddenAttrs.has(name)) continue;
          const isData = allowData && SAFE_DATA_ATTR_RE.test(name);
          const isAria = allowAria && SAFE_ARIA_ATTR_RE.test(name);
          const inBuiltIn = GLOBAL_ALLOWED_ATTRS.has(name) || (tagAttrs && tagAttrs.has(name));
          const allowed = customAllowedAttrs
            ? (customAllowedAttrs.has(name) || isData || isAria) && (inBuiltIn || isData || isAria)
            : (inBuiltIn || isData || isAria);
          if (!allowed) continue;

          if (name === 'href') {
            if (!isSafeUrl(value, true)) continue;
            cleanEl.setAttribute('href', value.trim());
          } else if (name === 'src') {
            if (!isSafeUrl(value, false)) continue;
            cleanEl.setAttribute('src', value.trim());
          } else if (name === 'style') {
            const safeCss = sanitizeStyle(value);
            if (safeCss) cleanEl.setAttribute('style', safeCss);
          } else if (name === 'target') {
            if (value === '_blank' || value === '_self') cleanEl.setAttribute('target', value);
          } else if (tag === 'button' && name === 'type') {
            cleanEl.setAttribute('type', 'button');
          } else {
            cleanEl.setAttribute(name, value);
          }
        }
        if (tag === 'a' && cleanEl.getAttribute('target') === '_blank') {
          cleanEl.setAttribute('rel', 'noopener noreferrer');
        }
        cloneChildren(child, cleanEl);
        targetParent.appendChild(cleanEl);
      }
    }

    cloneChildren(parsed.body, fragment);
    return fragment;
  }

  function sanitize(dirty, config = {}) {
    const fragment = sanitizeToFragment(dirty, config);
    if (config && config.RETURN_DOM_FRAGMENT) return fragment;
    const wrapper = global.document.createElement('div');
    wrapper.appendChild(fragment);
    return wrapper.innerHTML;
  }

  function setSafeHtml(el, html, config) {
    if (!el) return;
    el.replaceChildren(sanitizeToFragment(html, config));
  }

  global.DOMPurify = {
    version: 'local-allowlist-1.0',
    isSupported: typeof global.DOMParser === 'function',
    sanitize,
  };
  global.FabulaSanitizer = { sanitizeToFragment, setSafeHtml };
  global.setSafeHtml = setSafeHtml;
})(window);
