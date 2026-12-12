import { clearAuth, getToken, setCachedUser, setToken, type AdminUser } from "../lib/auth.ts";

type ApiError = {
  detail?: string | { msg?: string }[] | { message?: string; code?: string | number };
};

// 将 FastAPI 的校验错误或业务错误转换为可读文案
function errorMessage(data: ApiError, status: number): string {
  const detail = data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail[0]?.msg) return detail[0].msg;
  if (detail && typeof detail === "object" && "message" in detail && typeof detail.message === "string") {
    return detail.message;
  }
  return `请求失败 (${status})`;
}

// 为管理接口附加会话信息，统一处理响应与登录失效
export async function api<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const headers = new Headers(options.headers);
  if (!headers.has("Content-Type") && options.body && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);

  const res = await fetch(path, { ...options, headers });
  const isLoginRequest = path.split("?")[0] === "/api/auth/login";
  if (res.status === 401 && !isLoginRequest) {
    // A previous session's response must never clear a newer login.
    if (token === getToken()) {
      clearAuth();
      if (!window.location.pathname.startsWith("/login")) window.location.href = "/login";
    }
    throw Object.assign(new Error("未登录或登录已失效"), { status: 401 });
  }
  if (res.status === 204 || res.status === 205) return undefined as T;
  const data = await res.json().catch(() => {
    if (res.ok) throw new Error("服务返回的内容不是有效的 JSON，请检查 API 地址");
    return {};
  });
  if (!res.ok) {
    throw Object.assign(new Error(errorMessage(data, res.status)), { status: res.status });
  }
  return data as T;
}

// 登录后读取用户资料并验证管理员权限
export async function loginAsAdmin(email: string, password: string): Promise<AdminUser> {
  const tokenRes = await api<{ access_token: string }>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
  setToken(tokenRes.access_token);
  const me = await api<AdminUser>("/api/auth/me");
  if (me.role !== "admin") {
    clearAuth();
    throw new Error("该账号没有管理员权限");
  }
  setCachedUser(me);
  return me;
}

// 保持既有导入路径兼容，新增接口类型按领域存放在 types/。
export type * from "./types/common";
export type * from "./types/analytics";
export type * from "./types/finance";
export type * from "./types/projects";
export type * from "./types/tasks";
export type * from "./types/settings";
