export type TaskStatus =
  | "created"
  | "awaiting_confirmation"
  | "confirmed"
  | "failed";

export type TaskMode = "demo" | "upload";

export interface Product {
  id: string;
  task_id: string;
  sku: string;
  name: string;
  category: string;
  material: string;
  size: string;
  color: string;
  image_filename: string;
  image_url: string | null;
  missing_fields: string[];
  updated_at: string;
}

export interface TaskFile {
  id: string;
  kind: string;
  original_name: string;
  url: string | null;
}

export interface TaskSummary {
  id: string;
  title: string;
  mode: TaskMode;
  status: TaskStatus;
  created_at: string;
  updated_at: string;
  product_count: number;
  missing_count: number;
}

export interface TaskDetail extends TaskSummary {
  products: Product[];
  files: TaskFile[];
}

export interface AgentCapability {
  id: string;
  name: string;
  description: string;
  implemented: boolean;
}

export interface ProductUpdate {
  sku?: string;
  name?: string;
  category?: string;
  material?: string;
  size?: string;
  color?: string;
}

export type AgentRunStatus =
  | "succeeded"
  | "needs_confirmation"
  | "failed"
  | "unavailable";

export interface PendingItem {
  product_id: string;
  sku: string;
  missing_fields: string[];
}

export interface AgentArtifactRef {
  kind: string;
  name: string;
  url: string | null;
}

export interface AgentResult {
  status: AgentRunStatus;
  output: Record<string, unknown>;
  pending_items: PendingItem[];
  artifact_refs: AgentArtifactRef[];
}

export interface AgentRun {
  run_id: string;
  task_id: string;
  capability_id: string;
  status: "running" | AgentRunStatus;
  started_at: string;
  finished_at: string | null;
  result: AgentResult | null;
  error: string | null;
}
