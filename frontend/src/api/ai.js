import { getToken } from "@/utils/auth";
import request from "@/utils/request";

export function chatApi(data) {
  return request({ url: "/api/ai/chat", method: "post", data });
}

/**
 * SSE 流式对话。onEvent(evt) 每收到一条 data 回调一次。
 */
export async function chatStreamApi(data, onEvent) {
  const baseURL = (import.meta.env.VITE_API_BASE_URL || "")
    .trim()
    .replace(/\/+$/, "");
  const token = getToken();
  const res = await fetch(`${baseURL}/api/ai/chat/stream`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      // EventSource 带不了自定义头；fetch 可以带 JWT
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(data),
  });

  if (res.status === 401) {
    throw new Error("登录已失效，请重新登录");
  }
  if (!res.ok || !res.body) {
    throw new Error("流式接口请求失败");
  }

  const contentType = res.headers.get("content-type") || "";
  // 若被全局异常收成普通 JSON，不能按 SSE 去拆
  if (!contentType.includes("text/event-stream")) {
    const payload = await res.json().catch(() => null);
    throw new Error(payload?.message || "流式接口返回异常");
  }

  // getReader：按二进制块读响应体，不是等全部下载完
  const reader = res.body.getReader();
  const decoder = new TextDecoder("utf-8");
  // TCP 分块可能拆开汉字、JSON 或帧分隔符，保留不完整的尾部。
  let buffer = "";
  let completed = false;

  const dispatch = (frame) => {
    const raw = frame
      .split(/\r?\n/)
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).replace(/^ /, ""))
      .join("\n");
    if (!raw.trim()) return;
    if (raw.trim() === "[DONE]") {
      completed = true;
      return;
    }
    let event;
    try {
      event = JSON.parse(raw);
    } catch {
      throw new Error("流式数据格式异常，请重试");
    }
    // 回调错误应向上传递，不能被当作 JSON 解析失败吞掉。
    onEvent(event);
    completed = event.type === "done" || event.type === "error";
  };

  try {
    while (!completed) {
      const { done, value } = await reader.read();
      buffer += done
        ? decoder.decode()
        : decoder.decode(value, { stream: true });
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() || "";
      for (const frame of frames) {
        dispatch(frame);
        if (completed) break;
      }
      if (done) {
        if (!completed && buffer.trim()) dispatch(buffer);
        if (!completed) throw new Error("连接已中断，回答可能不完整，请重试");
        break;
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
