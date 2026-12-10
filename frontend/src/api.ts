import type {
  ChatHistory,
  ChatThread,
  InsuranceCategory,
  PlanInterrupt,
  Product,
} from './types';

export const API_BASE = '/api/v1';

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    /** 机器可读的错误码（后端下发的 `code`）。前端据此做差异化引导。 */
    readonly code?: string,
    /** 未知异常时服务端下发的错误编号，用户报障时凭它定位日志。 */
    readonly traceId?: string,
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

/**
 * 从错误响应体里提取可直接展示给用户的文案。
 *
 * 按顺序尝试：
 * 1. 统一错误契约 `{"code": ..., "message": ...}` 的 message；
 * 2. FastAPI 通用错误 `{"detail": "文本"}` 的 detail；
 * 3. FastAPI 字段级校验错误 `{"detail": [{msg: "文本"}]}` 的第一条 msg；
 * 4. 都不满足则返回 fallback。
 *
 * 数组和对象**绝不**直接转成文案——那正是 "[object Object]" 的来源。
 * 提取不到就回退到调用方给的默认文案，绝不把 undefined 之类的非文案内容抛给页面。
 */
export function extractErrorMessage(body: unknown, fallback: string): string {
  if (!body || typeof body !== 'object') {
    return fallback;
  }
  const { message, detail } = body as { message?: unknown; detail?: unknown };

  // 1. 统一契约
  if (typeof message === 'string' && message.trim()) {
    return message;
  }
  // 2. FastAPI 通用错误
  if (typeof detail === 'string' && detail.trim()) {
    return detail;
  }
  // 3. FastAPI 字段级校验错误：detail 是对象数组，只取字符串的 msg
  if (Array.isArray(detail)) {
    for (const item of detail) {
      if (item && typeof item === 'object') {
        const msg = (item as { msg?: unknown }).msg;
        if (typeof msg === 'string' && msg.trim()) {
          return msg;
        }
      }
    }
  }
  // 4. 提取不出来就用兜底文案
  return fallback;
}

/** 从错误响应体里提取机器可读的错误码（没有就返回 undefined）。 */
export function extractErrorCode(body: unknown): string | undefined {
  if (!body || typeof body !== 'object') {
    return undefined;
  }
  const { code } = body as { code?: unknown };
  return typeof code === 'string' && code.trim() ? code : undefined;
}

/** 从错误响应体里提取错误编号（仅未预期异常的下发）。 */
export function extractTraceId(body: unknown): string | undefined {
  if (!body || typeof body !== 'object') {
    return undefined;
  }
  const { trace_id: traceId } = body as { trace_id?: unknown };
  return typeof traceId === 'string' && traceId.trim() ? traceId : undefined;
}

/**
 * 把一次失败的请求收敛成一个 `ApiError`。
 *
 * **这是全站唯一的错误处理实现**：`request` / `authorizedBusinessRequest` /
 * `agentRequest` / `streamChat` 四个包装函数都走这里，不再各写一份。
 *
 * 三类失败统一收敛为可读中文，绝不把浏览器 / 运行时的原始英文错误上屏：
 * 1. **HTTP 失败**（响应体里有契约结构）：取 `message`，取不到就用调用方给的兜底文案；
 * 2. **响应体解析失败**（成功状态码但响应体不是 JSON）：用调用方给的兜底文案；
 * 3. **网络层失败**（`fetch` 抛错，比如断网）：用调用方给的兜底文案。
 *
 * `fallback` 是**必填**参数：兜底文案由调用方按语境给出
 * （"产品加载失败" / "删除会话失败"），编译期漏传会直接报错，
 * 不会静默退化成同一句通用兜底。
 */
async function toApiError(
  response: Response,
  fallback: string,
): Promise<ApiError> {
  const body = await response.json().catch(() => null);
  return new ApiError(
    extractErrorMessage(body, fallback),
    response.status,
    extractErrorCode(body),
    extractTraceId(body),
  );
}

/**
 * 把一个**非 HTTP 失败**（网络异常、响应体解析异常）收敛成 `ApiError`。
 *
 * 浏览器抛的是原生 `TypeError`（Chrome 的 "Failed to fetch"、Safari 的 "Load failed"），
 * JSON 解析失败抛的是 `SyntaxError`（"Unexpected token '<' ..."）——
 * 这些原文对终端用户毫无意义，一律换成调用方给的兜底文案。
 */
function toTransportError(reason: unknown, fallback: string): ApiError {
  // 已经是 ApiError（例如 SSE 错误事件）就原样透传，别把错误码丢了
  if (reason instanceof ApiError) {
    return reason;
  }
  return new ApiError(fallback, 0);
}

/** 主动取消（AbortController）不是失败：原样抛出，让调用方识别并忽略。 */
function isAbortError(reason: unknown): boolean {
  return reason instanceof DOMException && reason.name === 'AbortError';
}

async function request<T>(
  path: string,
  init: RequestInit | undefined,
  fallback: string,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        ...init?.headers,
      },
    });
  } catch (reason) {
    if (isAbortError(reason)) throw reason;
    throw toTransportError(reason, fallback);
  }
  if (!response.ok) {
    throw await toApiError(response, fallback);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  try {
    return (await response.json()) as T;
  } catch {
    // 成功状态码但响应体不是合法 JSON：同样收敛为可读文案
    throw new ApiError(fallback, response.status);
  }
}

async function authorizedBusinessRequest<T>(
  path: string,
  userId: number,
  init: RequestInit | undefined,
  fallback: string,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        'x-user-id': String(userId),
        ...init?.headers,
      },
    });
  } catch (reason) {
    if (isAbortError(reason)) throw reason;
    throw toTransportError(reason, fallback);
  }
  if (!response.ok) {
    throw await toApiError(response, fallback);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  try {
    return (await response.json()) as T;
  } catch {
    throw new ApiError(fallback, response.status);
  }
}

async function agentRequest<T>(
  path: string,
  userId: number,
  init: RequestInit | undefined,
  fallback: string,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: {
        'Content-Type': 'application/json',
        'x-user-id': String(userId),
        ...init?.headers,
      },
    });
  } catch (reason) {
    if (isAbortError(reason)) throw reason;
    throw toTransportError(reason, fallback);
  }
  if (!response.ok) {
    throw await toApiError(response, fallback);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  try {
    return (await response.json()) as T;
  } catch {
    throw new ApiError(fallback, response.status);
  }
}

export function listProducts(
  category: InsuranceCategory | 'all',
  signal?: AbortSignal,
): Promise<Product[]> {
  const params = new URLSearchParams();
  if (category !== 'all') {
    params.set('category', category);
  }
  const query = params.toString();
  return request<Product[]>(
    `/products${query ? `?${query}` : ''}`,
    { signal },
    '产品加载失败，请稍后重试',
  );
}

export function markPlanItemInsured(
  userId: number,
  planId: string,
  itemId: string,
): Promise<unknown> {
  return authorizedBusinessRequest<unknown>(
    `/insurance-plans/${encodeURIComponent(planId)}/items/${encodeURIComponent(itemId)}/insured`,
    userId,
    { method: 'PATCH' },
    '投保状态更新失败，请稍后重试',
  );
}

export function getInsurancePlan(userId: number, planId: string): Promise<unknown> {
  return authorizedBusinessRequest<unknown>(
    `/insurance-plans/${encodeURIComponent(planId)}`,
    userId,
    undefined,
    '保险方案加载失败，请稍后重试',
  );
}

export function listChatThreads(userId: number): Promise<ChatThread[]> {
  return agentRequest<ChatThread[]>(
    '/chat-threads',
    userId,
    undefined,
    '会话列表加载失败，请稍后重试',
  );
}

export function createChatThread(userId: number, title = '保险咨询'): Promise<ChatThread> {
  return agentRequest<ChatThread>(
    '/chat-threads',
    userId,
    {
      method: 'POST',
      body: JSON.stringify({ title }),
    },
    '新建会话失败，请稍后重试',
  );
}

export function getChatHistory(userId: number, threadId: string): Promise<ChatHistory> {
  return agentRequest<ChatHistory>(
    `/chat-threads/${threadId}/messages`,
    userId,
    undefined,
    '会话历史加载失败，请稍后重试',
  );
}

export function renameChatThread(
  userId: number,
  threadId: string,
  title: string,
): Promise<ChatThread> {
  return agentRequest<ChatThread>(
    `/chat-threads/${threadId}`,
    userId,
    {
      method: 'PATCH',
      body: JSON.stringify({ title }),
    },
    '重命名会话失败，请稍后重试',
  );
}

export async function deleteChatThread(userId: number, threadId: string): Promise<void> {
  await agentRequest<void>(
    `/chat-threads/${threadId}`,
    userId,
    { method: 'DELETE' },
    '删除会话失败，请稍后重试',
  );
}

/**
 * 发起一次流式对话。
 *
 * **流完整性校验：**
 * 后端约定用 `event: done` 收尾。流被截断（连接中断、服务端提前结束）时，
 * `done` 不会到达 —— 此时 MUST 按失败处理并给出可读提示，
 * 绝不能把半截回答当作完整回复交给页面渲染。
 */
export async function streamChat(
  userId: number,
  threadId: string,
  input: { message?: string; decision?: Record<string, unknown> },
  handlers: {
    onMessage: (chunk: string) => void;
    onAdditionalInfo?: (info: unknown) => void;
    onInterrupt?: (interrupt: PlanInterrupt) => void;
  },
): Promise<void> {
  const fallback = '消息发送失败，请稍后重试';
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/chat`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'x-user-id': String(userId),
      },
      body: JSON.stringify({ thread_id: threadId, ...input }),
    });
  } catch (reason) {
    if (isAbortError(reason)) throw reason;
    throw toTransportError(reason, fallback);
  }
  if (!response.ok || !response.body) {
    throw await toApiError(response, fallback);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let completed = false;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split(/\r?\n\r?\n/);
      buffer = parts.pop() ?? '';
      for (const eventText of parts) {
        handleSseEvent(eventText, handlers, () => {
          completed = true;
        });
      }
    }
    if (buffer.trim()) {
      handleSseEvent(buffer, handlers, () => {
        completed = true;
      });
    }
  } catch (reason) {
    // 读流途中断网等异常：同样收敛为可读文案，不把英文原文透给页面
    throw toTransportError(reason, fallback);
  }
  if (!completed) {
    // 流没有正常收尾：半截回答不是完整回复，按失败处理
    throw new ApiError('对话中断，请稍后重试', 0, 'STREAM_INTERRUPTED');
  }
}

function handleSseEvent(
  eventText: string,
  handlers: {
    onMessage: (chunk: string) => void;
    onAdditionalInfo?: (info: unknown) => void;
    onInterrupt?: (interrupt: PlanInterrupt) => void;
  },
  onDone: () => void,
) {
  const lines = eventText.split(/\r?\n/);
  const event = lines.find((line) => line.startsWith('event:'))?.slice(6).trim();
  const data = lines
    .filter((line) => line.startsWith('data:'))
    .map((line) => line.slice(5).trimStart())
    .join('\n');
  if (!data) return;
  if (event === 'message') {
    handlers.onMessage(parseSseMessage(data));
    return;
  }
  if (event === 'interrupt') {
    const interrupt = parseInterrupt(data);
    if (interrupt) handlers.onInterrupt?.(interrupt);
    return;
  }
  if (event === 'additional_info') {
    handlers.onAdditionalInfo?.(parseJsonLike(data) ?? data);
    return;
  }
  if (event === 'error') {
    // 服务端发的流内错误事件：载荷与接口错误响应同构 {"code", "message"}。
    // 抛出去交给页面按"失败"处理 —— 绝不渲染成一条助手聊天气泡。
    const body = parseErrorPayload(data);
    const code = extractErrorCode(body) ?? 'INTERNAL_ERROR';
    const message = extractErrorMessage(body, '对话失败，请稍后重试');
    throw new ApiError(message, 0, code);
  }
  if (event === 'done') {
    onDone();
  }
}

function parseSseMessage(data: string): string {
  try {
    const value = JSON.parse(data) as unknown;
    return typeof value === 'string' ? value : JSON.stringify(value);
  } catch {
    return data;
  }
}

function parseInterrupt(data: string): PlanInterrupt | null {
  const parsed = parseJsonLike(data);
  const value = Array.isArray(parsed) ? parsed[0] : parsed;
  if (!value || typeof value !== 'object') return null;
  const candidate = value as Partial<PlanInterrupt>;
  if (!('plan' in candidate) || typeof candidate.confirm_info !== 'string') return null;
  return {
    plan: candidate.plan,
    confirm_info: candidate.confirm_info,
    action: Array.isArray(candidate.action)
      ? candidate.action.filter((item): item is 'approve' | 'reject' =>
          item === 'approve' || item === 'reject',
        )
      : ['approve', 'reject'],
  };
}

function parseJsonLike(data: string): unknown {
  try {
    return JSON.parse(data);
  } catch {
    return null;
  }
}

/**
 * 解析流内错误事件的载荷。
 *
 * FastAPI 的 SSE 序列化会把 `data` 再 JSON 编码一层，所以后端
 * `json.dumps({"code": ..., "message": ...})` 落到线上是
 * `"{\"code\": ..., \"message\": ...}"` —— 一个**装着 JSON 对象的字符串**。
 * 因此这里要解析两次：第一次拿到字符串，第二次才拿到对象。
 * （直接传对象给 `ServerSentEvent` 也一样会被编码成这一层。）
 */
function parseErrorPayload(data: string): unknown {
  const first = parseJsonLike(data);
  if (typeof first === 'string') {
    return parseJsonLike(first);
  }
  return first;
}
