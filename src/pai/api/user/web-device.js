/* Registers this browser as a "Web" device of the signed-in user and keeps it online.
   window.PAIWebDevice.start(token)  -> after sign-in / on page load; resolves to the device id or null
   window.PAIWebDevice.id()          -> id to send as X-PAI-Device-Id
   Never throws: a failure here must not break sign-in. */
(function () {
  "use strict";
  const KEY = "pai.web.device_id", API = "/api/v1";
  const ls = { get(k) { try { return localStorage.getItem(k); } catch { return null; } },
               set(k, v) { try { localStorage.setItem(k, v); } catch {} } };
  let timer = null;

  function describe() {
    const ua = navigator.userAgent || "";
    const uad = navigator.userAgentData;
    const pick = (list) => { for (const [re, name] of list) { const m = ua.match(re); if (m) return [name, m[1] || ""]; } return null; };
    const [browser, bver] = pick([[/Edg\/([\d.]+)/, "Edge"], [/OPR\/([\d.]+)/, "Opera"], [/Firefox\/([\d.]+)/, "Firefox"],
      [/(?:Chrome|CriOS)\/([\d.]+)/, "Chrome"], [/Version\/([\d.]+).*Safari/, "Safari"]]) || ["Browser", ""];
    const [os, osver] = pick([[/Windows NT ([\d.]+)/, "Windows"], [/Android ([\d.]+)/, "Android"], [/(?:iPhone|CPU) OS ([\d_]+)/, "iOS"],
      [/Mac OS X ([\d_.]+)/, "macOS"], [/CrOS \S+ ([\d.]+)/, "ChromeOS"], [/Linux()/, "Linux"]]) || [(uad && uad.platform) || "Unknown OS", ""];
    const mobile = /Mobi|Android.+Mobile|iPhone/.test(ua) || (uad && uad.mobile);
    const tablet = /iPad|Tablet|Android(?!.*Mobile)/.test(ua);
    return {
      name: `${browser} on ${os}`,
      device_type: tablet ? "tablet" : mobile ? "phone" : "desktop",
      platform_version: `${browser} ${bver}`.trim(),
      os_version: `${os} ${osver.replace(/_/g, ".")}`.trim(),
    };
  }

  async function call(path, token, body) {
    return fetch(API + path, { method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
      body: JSON.stringify(body || {}) });
  }

  async function register(token) {
    const d = describe();
    const r = await call("/devices/register", token, {
      device_id: ls.get(KEY) || null,
      device: { name: d.name, device_type: d.device_type, app_version: "web", runtime_version: "web", platform: "web",
        platform_version: d.platform_version, os_version: d.os_version, architecture: "unknown",
        hostname: location.host, capabilities: [] },
    });
    if (!r.ok) return null;
    const data = await r.json();
    ls.set(KEY, data.device_id);
    return data.device_id;
  }

  async function start(token) {
    try {
      if (!token) return null;
      stop();
      const id = await register(token);
      if (!id) return null;
      const beat = async () => {
        if (document.hidden) return;
        try { const r = await call("/devices/" + encodeURIComponent(id) + "/heartbeat", token, {});
              if (r.status === 404) { stop(); await start(token); } } catch {}
      };
      timer = setInterval(beat, 30000);
      return id;
    } catch { return null; }
  }
  function stop() { if (timer) { clearInterval(timer); timer = null; } }

  window.PAIWebDevice = { start, stop, id: () => ls.get(KEY) };
})();
