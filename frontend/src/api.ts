// Thin fetch wrapper: same-origin cookies, CSRF header on writes, typed errors.

let csrfToken: string | null = null;
export function setCsrf(t: string | null) {
  csrfToken = t;
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(method: string, path: string, body?: unknown, isForm = false): Promise<T> {
  const headers: Record<string, string> = {};
  if (method !== "GET" && csrfToken) headers["X-CSRF-Token"] = csrfToken;
  let payload: BodyInit | undefined;
  if (body !== undefined) {
    if (isForm) payload = body as FormData;
    else {
      headers["Content-Type"] = "application/json";
      payload = JSON.stringify(body);
    }
  }
  const res = await fetch(path, { method, headers, body: payload, credentials: "same-origin" });
  const text = await res.text();
  let data: any = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!res.ok) {
    const detail = data && typeof data === "object" && "detail" in data ? data.detail : res.statusText;
    throw new ApiError(res.status, typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data as T;
}

export const api = {
  get: <T,>(p: string) => request<T>("GET", p),
  post: <T,>(p: string, b?: unknown) => request<T>("POST", p, b ?? {}),
  del: <T,>(p: string) => request<T>("DELETE", p),
  patch: <T,>(p: string, b?: unknown) => request<T>("PATCH", p, b ?? {}),
  upload: <T,>(p: string, form: FormData) => request<T>("POST", p, form, true),
};

// ---- types shared by pages
export type Role = "owner" | "admin" | "accountant" | "client";
export interface WorkspaceRef { id: string; name: string }
export interface FirmRef { id: string; name: string; role: Role; workspaces: WorkspaceRef[] }
export interface Me { user: { id: string; email: string; name: string }; firms: FirmRef[]; csrf_token: string }

export interface Doc {
  id: string; filename: string; kind: string; status: string; stage: string | null; failed_stage: string | null;
  error_code: string | null; error_message: string | null; doc_type: string | null; title: string | null;
  page_count: number | null; size_bytes: number; created_at: number; ready_at: number | null; sha256: string;
  job?: { attempts: number; max_attempts: number; status: string; next_retry_in_s: number | null };
}

export interface Citation {
  n: number; document_id: string; filename: string; page: number; bbox: number[] | null; quote: string;
  section: string | null; context: string | null; kind: string; highlight_boxes: { bbox: number[]; page?: number | null }[];
  label: string | null; uncertain: boolean; link: string;
}

export interface AskResponse {
  answer: string; status: "answered" | "partial" | "not_found" | "conflict"; citations: Citation[];
  evidence: any[]; mode: string; answerer: string; elapsed_ms: number; sub_questions?: string[];
  cache: { status: "hit" | "miss" | "bypass"; key: string; generation: number; age_s?: number; hits?: number; ttl_s: number };
  index: { generation: number; documents_still_processing: number; note: string | null };
  scope: { firm: string; workspace: string; document_id: string | null };
  searched_documents?: number; llm_note?: string;
}

export function fmtBytes(n: number) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export function fmtTime(t: number | null | undefined) {
  if (!t) return "—";
  return new Date(t * 1000).toLocaleString();
}
