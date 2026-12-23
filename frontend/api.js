/**
 * Options Radar API Client
 * Stores API Base URL & Bearer Token strictly in browser localStorage (never hardcoded).
 */

const STORAGE_URL_KEY = "options_radar_api_url";
const STORAGE_TOKEN_KEY = "options_radar_api_token";

export class ApiError extends Error {
  constructor(message, status = 0, payload = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }
}

export const RadarApi = {
  getConfig() {
    const baseUrl = (localStorage.getItem(STORAGE_URL_KEY) || "").trim().replace(/\/+$/, "");
    const token = (localStorage.getItem(STORAGE_TOKEN_KEY) || "").trim();
    return { baseUrl, token };
  },

  saveConfig(baseUrl, token) {
    const cleanUrl = (baseUrl || "").trim().replace(/\/+$/, "");
    const cleanToken = (token || "").trim();
    localStorage.setItem(STORAGE_URL_KEY, cleanUrl);
    localStorage.setItem(STORAGE_TOKEN_KEY, cleanToken);
  },

  clearConfig() {
    localStorage.removeItem(STORAGE_URL_KEY);
    localStorage.removeItem(STORAGE_TOKEN_KEY);
  },

  isConfigured() {
    const { baseUrl, token } = this.getConfig();
    return Boolean(baseUrl && token);
  },

  async request(path, options = {}) {
    const { baseUrl, token } = this.getConfig();
    if (!baseUrl) {
      throw new ApiError("请先在「连接设置」中配置 AWS 后端 API 地址", 0);
    }

    const headers = { ...(options.headers || {}) };
    if (options.body !== undefined && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    if (!options.public) {
      if (!token) {
        throw new ApiError("请先在「连接设置」中填写 Bearer Token", 401);
      }
      headers["Authorization"] = `Bearer ${token}`;
    }

    let resp;
    try {
      resp = await fetch(`${baseUrl}${path}`, {
        method: options.method || "GET",
        headers,
        body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      });
    } catch (err) {
      throw new ApiError(
        `无法连接后端 (${baseUrl})：请确认服务在线、HTTPS 证书有效且 CORS 允许当前域名`,
        0
      );
    }

    if (options.responseType === "blob") {
      if (!resp.ok) {
        const text = await resp.text().catch(() => "");
        throw new ApiError(text || `HTTP ${resp.status}`, resp.status);
      }
      return resp.blob();
    }

    const text = await resp.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      data = text;
    }

    if (!resp.ok) {
      const detail =
        (data && typeof data === "object" && (data.detail || data.message)) ||
        (typeof data === "string" && data) ||
        `HTTP ${resp.status}`;
      throw new ApiError(String(detail), resp.status, data);
    }

    return data;
  },

  async testConnection(baseUrl, token) {
    const cleanUrl = (baseUrl || "").trim().replace(/\/+$/, "");
    const cleanToken = (token || "").trim();
    if (!cleanUrl) {
      throw new ApiError("API 地址不能为空", 0);
    }
    let healthResp;
    try {
      healthResp = await fetch(`${cleanUrl}/health`);
    } catch {
      throw new ApiError("网络不可达或被浏览器 Mixed Content / CORS 拦截", 0);
    }
    if (!healthResp.ok) {
      throw new ApiError(`/health 返回异常状态码 ${healthResp.status}`, healthResp.status);
    }
    const health = await healthResp.json();

    if (!cleanToken) {
      throw new ApiError("Token 不能为空", 401);
    }
    const authResp = await fetch(`${cleanUrl}/api/dashboard`, {
      headers: { Authorization: `Bearer ${cleanToken}` },
    });
    if (authResp.status === 401) {
      throw new ApiError("Bearer Token 校验失败 (401 Unauthorized)", 401);
    }
    if (!authResp.ok) {
      throw new ApiError(`鉴权接口异常 (${authResp.status})`, authResp.status);
    }
    return { health, ok: true };
  },

  health() {
    return this.request("/health", { public: true });
  },

  getDashboard() {
    return this.request("/api/dashboard");
  },

  runScan(provider = null) {
    return this.request("/api/scan/run", {
      method: "POST",
      body: provider ? { provider } : {},
    });
  },

  getCandidates({ date = "", direction = "ALL", decision = "ALL" } = {}) {
    const params = new URLSearchParams();
    if (date) params.set("date", date);
    if (direction) params.set("direction", direction);
    if (decision) params.set("decision", decision);
    return this.request(`/api/candidates?${params.toString()}`);
  },

  executeCandidate(id, payload) {
    return this.request(`/api/candidates/${id}/execute`, {
      method: "POST",
      body: payload,
    });
  },

  skipCandidate(id, notes = "") {
    return this.request(`/api/candidates/${id}/skip`, {
      method: "POST",
      body: notes ? { notes } : {},
    });
  },

  getPositions({ status = "OPEN", shadow = 0 } = {}) {
    const params = new URLSearchParams({ status, shadow: String(shadow) });
    return this.request(`/api/positions?${params.toString()}`);
  },

  refreshPositions() {
    return this.request("/api/positions/refresh", { method: "POST" });
  },

  closePosition(id, payload = {}) {
    return this.request(`/api/positions/${id}/close`, {
      method: "POST",
      body: payload,
    });
  },

  updatePositionRules(id, payload) {
    return this.request(`/api/positions/${id}/rules`, {
      method: "PATCH",
      body: payload,
    });
  },

  mockStep(payload) {
    return this.request("/api/mock/step", {
      method: "POST",
      body: payload,
    });
  },

  getAnalytics() {
    return this.request("/api/analytics");
  },

  exportAnalyticsCsv() {
    return this.request("/api/analytics/export.csv", { responseType: "blob" });
  },

  getNotifications(limit = 60) {
    return this.request(`/api/notifications?limit=${limit}`);
  },

  readAllNotifications() {
    return this.request("/api/notifications/read-all", { method: "POST" });
  },

  getSettings() {
    return this.request("/api/settings");
  },

  updateSettings(payload) {
    return this.request("/api/settings", {
      method: "PUT",
      body: payload,
    });
  },
};
