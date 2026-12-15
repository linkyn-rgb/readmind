(function () {
  // 本地 token、日志接口和批量发送参数
  var TOKEN_KEY = 'readmind_token';
  var LOG_ENDPOINT = '/logs';
  var LOG_BATCH = 50;
  var LOG_FLUSH_MS = 2000;
  var logQueue = [];
  var logTimer = null;

  // 读取当前登录 token。
  function token() {
    try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; }
  }

  // 保存 token。
  function setToken(value) {
    try { localStorage.setItem(TOKEN_KEY, value || ''); } catch (e) {}
  }

  // 清除 token。
  function clearToken() {
    try { localStorage.removeItem(TOKEN_KEY); } catch (e) {}
  }

  // 从后端错误体里取一条可读文案。
  function errorText(data) {
    if (!data) return '';
    if (typeof data === 'string') return data;
    // FastAPI 的 detail 可能是字符串、数组或对象
    var detail = data.detail;
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail)) {
      return detail.map(function (item) { return item.msg || ''; }).filter(Boolean).join('；');
    }
    if (detail && typeof detail === 'object') return detail.message || detail.code || '';
    return data.message || '';
  }

  // 按最大长度截断，防止日志过大。
  function truncate(value, limit) {
    value = String(value == null ? '' : value);
    return value.length > limit ? value.slice(0, limit) : value;
  }

  // 脱敏 JWT 和 password/token 等键值对。
  function redact(value) {
    return String(value == null ? '' : value)
      .replace(/eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/g, '[REDACTED_JWT]')
      .replace(/\b(password|passwd|token|authorization|api[_-]?key|secret)\b\s*[:=]\s*([^\s,;]+)/gi, '$1=[REDACTED]');
  }

  // 把 console 的参数转成字符串。
  function formatArg(value) {
    if (value === null) return 'null';
    if (value === undefined) return 'undefined';
    if (typeof value === 'string') return value;
    // Error 保留堆栈，普通对象转 JSON
    if (value instanceof Error) return value.stack || value.message || String(value);
    if (typeof value === 'object') {
      try { return JSON.stringify(value); } catch (e) { return String(value); }
    }
    return String(value);
  }

  // 把队列里的日志发到 /logs。
  function sendLogs(useBeacon) {
    if (!logQueue.length) return;
    // 一次最多发 50 条
    var items = logQueue.splice(0, LOG_BATCH);
    var payload = JSON.stringify({ logs: items });
    // 页面关闭时优先用 sendBeacon，避免请求被中断
    if (useBeacon && navigator.sendBeacon) {
      try {
        navigator.sendBeacon(LOG_ENDPOINT, new Blob([payload], { type: 'application/json' }));
        return;
      } catch (e) {}
    }
    // 普通情况下用 fetch；日志接口失败不抛给页面
    try {
      fetch(LOG_ENDPOINT, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: payload,
        keepalive: true
      }).catch(function () {});
    } catch (e) {}
  }

  // 2 秒后统一发送，避免每条日志都发一次请求。
  function scheduleLogFlush() {
    if (logTimer) return;
    logTimer = setTimeout(function () {
      logTimer = null;
      sendLogs(false);
    }, LOG_FLUSH_MS);
  }

  // 入队一条日志，超量时丢最早的。
  function report(level, message, source, stack, url) {
    try {
      // 补齐级别、脱敏字段、页面地址和客户端时间
      logQueue.push({
        level: ['debug', 'info', 'warn', 'error'].indexOf(level) === -1 ? 'info' : level,
        message: truncate(redact(message), 4000),
        source: truncate(redact(source), 300) || null,
        stack: stack ? truncate(redact(stack), 8000) : null,
        url: truncate(url || window.location.href, 1000),
        timestamp: new Date().toISOString()
      });
      // 队列最多保留 500 条，防止内存无限增长
      if (logQueue.length > 500) logQueue.splice(0, logQueue.length - 500);
      // 满一批立刻发，否则等定时器
      if (logQueue.length >= LOG_BATCH) sendLogs(false);
      else scheduleLogFlush();
    } catch (e) {}
  }

  // 包装 console 方法，同时保留原输出。
  function installConsoleCapture() {
    ['debug', 'log', 'info', 'warn', 'error'].forEach(function (method) {
      // 保存原始 console 方法，避免日志采集本身把输出吞掉
      var original = console[method];
      if (typeof original !== 'function') return;
      console[method] = function () {
        // 把参数拼成一条可读日志，再调用原方法
        var args = Array.prototype.slice.call(arguments);
        report(method === 'log' ? 'info' : method, args.map(formatArg).join(' '), 'console.' + method);
        return original.apply(console, arguments);
      };
    });
  }

  // 监听未捕获异常、Promise 拒绝和页面离开。
  function installErrorCapture() {
    // 脚本运行时异常
    window.addEventListener('error', function (event) {
      report(
        'error',
        event.message || (event.error && event.error.message) || 'script error',
        'window.error',
        event.error && event.error.stack,
        event.filename ? event.filename + ':' + event.lineno + ':' + event.colno : window.location.href
      );
    });
    // 未处理的 Promise 拒绝
    window.addEventListener('unhandledrejection', function (event) {
      var reason = event.reason;
      report(
        'error',
        reason && (reason.message || reason.stack) || String(reason),
        'unhandledrejection',
        reason && reason.stack
      );
    });
    // 页面隐藏或关闭前把队列补发
    window.addEventListener('pagehide', function () { sendLogs(true); });
    document.addEventListener('visibilitychange', function () {
      if (document.visibilityState === 'hidden') sendLogs(true);
    });
  }

  // 统一请求封装：拼 token、解析响应、处理 401。
  async function api(path, options) {
    // 复制 headers，避免改动调用方的原对象
    var opts = options || {};
    var headers = new Headers(opts.headers || {});
    var auth = token();
    if (auth) headers.set('Authorization', 'Bearer ' + auth);

    // 普通对象自动转 JSON；FormData 和 URLSearchParams 保持原样
    var body = opts.body;
    if (body && !(body instanceof FormData) && !(body instanceof URLSearchParams)) {
      if (typeof body !== 'string') {
        body = JSON.stringify(body);
        opts.body = body;
      }
      if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
    }
    opts.headers = headers;

    // 网络层异常也要进日志，然后继续抛给调用方
    var response;
    try {
      response = await fetch(path, opts);
    } catch (error) {
      report('error', '网络请求失败 ' + path.split('?')[0] + ': ' + (error.message || error), 'api', error.stack);
      throw error;
    }

    // 先读文本，再尝试解析 JSON
    var text = await response.text();
    var data = null;
    if (text) {
      try { data = JSON.parse(text); } catch (e) { data = text; }
    }
    if (!response.ok) {
      // 401 清理 token 并跳回登录页；登录接口自己决定不跳
      if (response.status === 401 && !opts.skipAuthRedirect) {
        clearToken();
        if (!/\/login\.html$/.test(window.location.pathname)) window.location.href = 'login.html';
      }
      // 4xx 记 warn，5xx 记 error
      var message = errorText(data) || ('请求失败（' + response.status + '）');
      report(response.status >= 500 ? 'error' : 'warn', 'API ' + response.status + ' ' + path.split('?')[0] + ': ' + message, 'api');
      // 把状态码和业务错误码挂到 Error 上
      var error = new Error(message);
      error.status = response.status;
      if (data && data.detail && typeof data.detail === 'object' && !Array.isArray(data.detail)) {
        error.code = data.detail.code;
      }
      throw error;
    }
    return data;
  }

  // 登录：表单提交账号密码，成功后保存 token。
  async function login(account, password) {
    var form = new URLSearchParams();
    form.set('username', account);
    form.set('password', password);
    var data = await api('/auth/login', {
      method: 'POST',
      body: form,
      skipAuthRedirect: true
    });
    setToken(data.access_token);
    return data;
  }

  // 注册：注册成功不自动写 token，由调用方再登录。
  async function register(payload) {
    return api('/auth/register', {
      method: 'POST',
      body: payload,
      skipAuthRedirect: true
    });
  }

  // 登出：请求服务端拉黑 token，无论成功与否都清本地 token。
  async function logout() {
    try {
      if (token()) await api('/auth/logout', { method: 'POST', skipAuthRedirect: true });
    } finally {
      clearToken();
    }
  }

  // 页面启动时安装日志采集
  installConsoleCapture();
  installErrorCapture();

  // 暴露日志工具，便于手动补报
  window.ReadMindLog = {
    report: report,
    flush: function () { sendLogs(false); },
    redact: redact
  };

  // 暴露给页面的统一 API
  window.ReadMindAPI = {
    api: api,
    login: login,
    register: register,
    logout: logout,
    token: token,
    setToken: setToken,
    clearToken: clearToken,
    errorText: errorText
  };
})();
