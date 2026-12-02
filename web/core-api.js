'use strict';
/* [FE-M10] 统一前端请求模块：标准 UI 请求头、默认 30 秒超时、非 JSON 错误响应兜底。 */
(() => {
  const UI_HEADERS = {
    'Accept': 'application/json',
    'X-Tulpa-UI': '1',
    'X-ChatWeave-UI': '1',
  };

  async function apiRequest(url, options = {}) {
    const { method = 'GET', body, headers, timeout = 30000, signal, cache = 'no-store', ...rest } = options;
    const requestHeaders = { ...UI_HEADERS, ...(headers || {}) };
    if (body !== undefined) requestHeaders['Content-Type'] = requestHeaders['Content-Type'] || 'application/json';
    const request = {
      ...rest,
      method,
      cache,
      headers: requestHeaders,
      signal: signal || AbortSignal.timeout(timeout),
    };
    if (body !== undefined) request.body = typeof body === 'string' ? body : JSON.stringify(body);
    const response = await fetch(url, request);
    // 后端 500/502 可能返回纯文本，直接 r.json() 会抛 SyntaxError。
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = data && typeof data.detail === 'string' ? data.detail : '';
      const error = new Error(detail || '请求未完成（HTTP ' + response.status + '）');
      error.status = response.status;
      error.data = data;
      throw error;
    }
    return data;
  }

  window.FabulaApi = { apiRequest };
})();
