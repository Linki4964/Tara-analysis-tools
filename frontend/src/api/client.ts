const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '';

export type DiagramProgress = (kind: 'step' | 'ok' | 'model', text: string) => void;

async function readDiagramStream<T>(body: ReadableStream<Uint8Array>, report: DiagramProgress): Promise<T> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let pending = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      pending += decoder.decode(value, { stream: !done });
      const lines = pending.split('\n');
      pending = done ? '' : lines.pop()!;
      for (const line of lines) {
        if (!line.trim()) continue;
        const event = JSON.parse(line);
        if (event.type === 'error') throw new Error(event.message || '架构生成失败');
        if (event.type === 'result' && event.result) return event.result as T;
        if (event.type !== 'progress' || !['step', 'ok', 'model'].includes(event.kind) || typeof event.text !== 'string') {
          throw new Error('架构生成返回了无效的进度记录');
        }
        report(event.kind, event.text);
      }
      if (done) throw new Error('生成连接已中断，尚未收到完整架构图');
    }
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}

async function request<T>(path: string, options: RequestInit = {}, report?: DiagramProgress): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers: {
      ...(options.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
      ...options.headers
    }
  });

  if (report && response.ok && response.headers.get('Content-Type')?.includes('application/x-ndjson') && response.body) {
    return readDiagramStream<T>(response.body, report);
  }
  const raw = await response.text();
  let data: Record<string, unknown> = {};
  try {
    data = raw ? JSON.parse(raw) as Record<string, unknown> : {};
  } catch {
    // Proxies and unhandled backend failures can return plain text / HTML.
    // Preserve that diagnostic instead of throwing a misleading JSON error.
    throw new Error(raw.trim().slice(0, 500) || `Request failed (${response.status})`);
  }
  if (!response.ok || data.success === false) {
    throw new Error(String(data.message || data.detail || data.error || 'Request failed'));
  }
  return data as T;
}

export function get<T>(path: string): Promise<T> {
  return request<T>(path);
}

export function post<T>(path: string, body: unknown, report?: DiagramProgress): Promise<T> {
  return request<T>(path, {
    method: 'POST',
    body: JSON.stringify(body)
  }, report);
}

export function patch<T>(path: string, body: unknown): Promise<T> {
  return request<T>(path, {
    method: 'PATCH',
    body: JSON.stringify(body)
  });
}

export function del<T>(path: string): Promise<T> {
  return request<T>(path, { method: 'DELETE' });
}

export function upload<T>(path: string, file: File, report?: DiagramProgress): Promise<T> {
  const body = new FormData();
  body.append('file', file);
  return request<T>(path, { method: 'POST', body }, report);
}
