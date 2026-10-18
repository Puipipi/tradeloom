import type {
  AgentCapability,
  AgentResult,
  AgentRun,
  Product,
  ProductUpdate,
  TaskDetail,
  TaskSummary,
} from "./types";

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.kind = "api";
    this.name = "ApiError";
    this.status = status;
  }

  kind: "api";
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    let detail = `请求失败（HTTP ${response.status}）`;
    try {
      const payload = (await response.json()) as { detail?: string };
      if (payload.detail) detail = payload.detail;
    } catch {
      // Keep the HTTP fallback when the server did not return JSON.
    }
    throw new ApiError(detail, response.status);
  }
  return (await response.json()) as T;
}

export const api = {
  health(): Promise<Record<string, string>> {
    return request("/api/health");
  },

  listTasks(): Promise<TaskSummary[]> {
    return request("/api/tasks");
  },

  getTask(id: string): Promise<TaskDetail> {
    return request(`/api/tasks/${id}`);
  },

  createDemoTask(): Promise<TaskDetail> {
    return request("/api/tasks/demo", { method: "POST" });
  },

  createUploadTask(
    title: string,
    productsCsv: File,
    images: File[],
  ): Promise<TaskDetail> {
    const body = new FormData();
    body.append("title", title);
    body.append("products_csv", productsCsv);
    images.forEach((image) => body.append("images", image));
    return request("/api/tasks", { method: "POST", body });
  },

  updateProduct(id: string, update: ProductUpdate): Promise<Product> {
    return request(`/api/products/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(update),
    });
  },

  confirmTask(id: string): Promise<TaskDetail> {
    return request(`/api/tasks/${id}/confirm`, { method: "POST" });
  },

  listAgents(): Promise<AgentCapability[]> {
    return request("/api/agents");
  },

  dispatchAgent(taskId: string, capabilityId: string): Promise<AgentResult> {
    return request(
      `/api/tasks/${taskId}/agents/${capabilityId}`,
      { method: "POST" },
    );
  },

  listAgentRuns(taskId: string): Promise<AgentRun[]> {
    return request(`/api/tasks/${taskId}/runs`);
  },
};

export function errorMessage(error: unknown): string {
  if (error instanceof Error) return error.message;
  return "操作失败，请稍后重试。";
}
