<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { api, errorMessage } from "../api";
import type {
  AgentCapability,
  AgentResult,
  AgentRun,
  TaskSummary,
} from "../types";

interface DiagramNode {
  id: string;
  name: string;
  kicker: string;
  description: string;
  input: string;
  output: string;
  state: "current" | "planned" | "shared";
  capabilityId?: string;
}

const props = defineProps<{
  tasks: TaskSummary[];
  initialTaskId: string | null;
}>();

const emit = defineEmits<{
  "task-selected": [id: string];
}>();

const capabilities = ref<AgentCapability[]>([]);
const loading = ref(true);
const error = ref("");
const selectedNodeId = ref("product_profile");
const selectedTaskId = ref("");
const running = ref(false);
const result = ref<AgentResult | null>(null);
const runs = ref<AgentRun[]>([]);
const runsLoading = ref(false);
const runsError = ref("");
let runsSequence = 0;
let dispatchSequence = 0;

const nodes: DiagramNode[] = [
  {
    id: "product_profile",
    capabilityId: "product_profile",
    name: "产品资料",
    kicker: "product_profile",
    description: "归一产品字段，按文件名与货号精确匹配图片，生成待确认项。",
    input: "task_id、文件引用、产品结构化 payload",
    output: "AgentResult：status、output、pending_items",
    state: "current",
  },
  {
    id: "quotation",
    capabilityId: "quotation",
    name: "询报价",
    kicker: "quotation",
    description: "接口已登记；没有真实报价数据和执行器，不会产生报价。",
    input: "任务标识、历史单据引用、询价结构化 payload",
    output: "规划为报价依据与区间结果；当前未接入",
    state: "planned",
  },
  {
    id: "catalog_package",
    capabilityId: "catalog_package",
    name: "目录备样",
    kicker: "catalog_package",
    description: "接口已登记；没有目录/PDF 生成执行器，不会产生成果文件。",
    input: "任务标识、已确认产品资料、输出规格",
    output: "规划为目录与备样文件引用；当前未接入",
    state: "planned",
  },
  {
    id: "shared_task_data",
    name: "共享任务资料",
    kicker: "task data",
    description: "SQLite 中持久化的任务、产品、图片和文件引用。",
    input: "任务状态、产品字段、上传文件引用",
    output: "所有能力共享的结构化任务上下文",
    state: "shared",
  },
];

const selectedNode = computed(
  () => nodes.find((node) => node.id === selectedNodeId.value) ?? nodes[0],
);

const selectedNodeImplemented = computed(() => {
  if (selectedNode.value.state === "shared") return true;
  return (
    capabilities.value.find(
      (capability) => capability.id === selectedNode.value.capabilityId,
    )?.implemented ?? false
  );
});

const canRun = computed(
  () =>
    selectedNode.value.id === "product_profile" &&
    Boolean(selectedTaskId.value) &&
    !running.value,
);

watch(
  [() => props.tasks, () => props.initialTaskId],
  ([tasks, requestedId]) => {
    const target =
      requestedId && tasks.some((task) => task.id === requestedId)
        ? requestedId
        : (tasks[0]?.id ?? "");
    if (target !== selectedTaskId.value) {
      selectedTaskId.value = target;
    }
  },
  { immediate: true },
);

watch(
  selectedTaskId,
  (id) => {
    runsSequence += 1;
    dispatchSequence += 1;
    result.value = null;
    error.value = "";
    runs.value = [];
    runsError.value = "";
    runsLoading.value = false;
    running.value = false;
    if (id) emit("task-selected", id);
    void loadRuns();
  },
  { immediate: true },
);

onMounted(async () => {
  try {
    capabilities.value = await api.listAgents();
  } catch (requestError) {
    error.value = errorMessage(requestError);
  } finally {
    loading.value = false;
  }
});

function selectNode(id: string) {
  selectedNodeId.value = id;
  result.value = null;
  error.value = "";
}

function capabilityStateLabel(node: DiagramNode): string {
  if (node.state === "shared") return "共享数据";
  const implemented = capabilities.value.find(
    (capability) => capability.id === node.capabilityId,
  )?.implemented;
  return implemented ? "当前实现" : "规划接口";
}

function runStatusLabel(status: AgentRun["status"]): string {
  const labels: Record<AgentRun["status"], string> = {
    running: "执行中",
    succeeded: "成功",
    needs_confirmation: "待确认",
    unavailable: "未接入",
    failed: "失败",
  };
  return labels[status];
}

function formatRunTime(value: string): string {
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(new Date(value));
}

function formatTaskDate(value: string): string {
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(value));
}

async function loadRuns() {
  const taskId = selectedTaskId.value;
  const sequence = ++runsSequence;
  if (!taskId) {
    runs.value = [];
    return;
  }
  runs.value = [];
  runsLoading.value = true;
  runsError.value = "";
  try {
    const nextRuns = await api.listAgentRuns(taskId);
    if (
      sequence !== runsSequence ||
      selectedTaskId.value !== taskId
    ) {
      return;
    }
    runs.value = nextRuns;
  } catch (requestError) {
    if (
      sequence !== runsSequence ||
      selectedTaskId.value !== taskId
    ) {
      return;
    }
    runsError.value = errorMessage(requestError);
  } finally {
    if (
      sequence === runsSequence &&
      selectedTaskId.value === taskId
    ) {
      runsLoading.value = false;
    }
  }
}

async function runProductProfile() {
  if (!canRun.value) return;
  const taskId = selectedTaskId.value;
  const sequence = ++dispatchSequence;
  running.value = true;
  error.value = "";
  result.value = null;
  try {
    const nextResult = await api.dispatchAgent(taskId, "product_profile");
    if (
      sequence !== dispatchSequence ||
      selectedTaskId.value !== taskId
    ) {
      return;
    }
    result.value = nextResult;
    await loadRuns();
  } catch (requestError) {
    if (
      sequence !== dispatchSequence ||
      selectedTaskId.value !== taskId
    ) {
      return;
    }
    error.value = errorMessage(requestError);
  } finally {
    if (
      sequence === dispatchSequence &&
      selectedTaskId.value === taskId
    ) {
      running.value = false;
    }
  }
}
</script>

<template>
  <section class="panel">
    <div class="panel-heading">
      <div>
        <h2>Agent 能力与协作关系</h2>
        <p>这是接口规划图，不是多个 Agent 已经互聊；只有明确标记的能力才会真实执行。</p>
      </div>
      <span class="tag demo-tag">本地演示</span>
    </div>

    <div v-if="loading" class="state-block">正在读取能力描述…</div>

    <div v-else class="agent-layout">
      <div class="collaboration-panel">
        <div data-testid="agent-map" class="collaboration-map">
          <svg
            class="connection-lines"
            viewBox="0 0 760 390"
            role="img"
            aria-label="产品资料、询报价、目录备样与共享任务资料的协作接口关系"
          >
            <path class="line current" d="M190 105 C285 105, 300 180, 380 195" />
            <path class="line planned" d="M570 105 C475 105, 460 180, 380 195" />
            <path class="line planned" d="M190 285 C285 285, 300 220, 380 205" />
            <circle cx="380" cy="195" r="6" class="junction" />
          </svg>

          <button
            type="button"
            data-testid="agent-node-product_profile"
            class="agent-node node-product"
            :class="{ selected: selectedNodeId === 'product_profile' }"
            @click="selectNode('product_profile')"
          >
            <span class="node-kicker mono">product_profile</span>
            <strong>产品资料</strong>
            <small>实线 · {{ capabilityStateLabel(nodes[0]) }}</small>
          </button>

          <button
            type="button"
            data-testid="agent-node-quotation"
            class="agent-node node-quotation"
            :class="{ selected: selectedNodeId === 'quotation' }"
            @click="selectNode('quotation')"
          >
            <span class="node-kicker mono">quotation</span>
            <strong>询报价</strong>
            <small>虚线 · 规划接口</small>
          </button>

          <button
            type="button"
            data-testid="agent-node-catalog_package"
            class="agent-node node-catalog"
            :class="{ selected: selectedNodeId === 'catalog_package' }"
            @click="selectNode('catalog_package')"
          >
            <span class="node-kicker mono">catalog_package</span>
            <strong>目录备样</strong>
            <small>虚线 · 规划接口</small>
          </button>

          <button
            type="button"
            data-testid="agent-node-shared_task_data"
            class="agent-node node-shared"
            :class="{ selected: selectedNodeId === 'shared_task_data' }"
            @click="selectNode('shared_task_data')"
          >
            <span class="node-kicker mono">task data</span>
            <strong>共享任务资料</strong>
            <small>SQLite · 真实持久化</small>
          </button>
        </div>
        <p class="map-caption">
          实线：当前本地执行路径；虚线：已保留接口、尚未接入。图不表示运行时消息或聊天记录。
        </p>
      </div>

      <aside data-testid="agent-node-detail" class="node-detail">
        <p class="mono product-sku">{{ selectedNode.kicker }}</p>
        <div class="product-card-heading">
          <h3>{{ selectedNode.name }}</h3>
          <span
            class="status-pill"
            :class="selectedNodeImplemented ? 'confirmed' : 'awaiting_confirmation'"
          >
            {{ capabilityStateLabel(selectedNode) }}
          </span>
        </div>
        <p>{{ selectedNode.description }}</p>

        <dl class="contract-list">
          <div>
            <dt>输入</dt>
            <dd>{{ selectedNode.input }}</dd>
          </div>
          <div>
            <dt>输出</dt>
            <dd>{{ selectedNode.output }}</dd>
          </div>
          <div>
            <dt>实现状态</dt>
            <dd>
              <template v-if="selectedNode.state === 'current'">
                本地执行器已实现；不使用模型，不做视觉识别。
              </template>
              <template v-else-if="selectedNode.state === 'shared'">
                当前工作台正在使用。
              </template>
              <template v-else>
                尚未接入。调用会返回 409，不会执行或生成占位成果。
              </template>
            </dd>
          </div>
        </dl>

        <template v-if="selectedNode.id === 'product_profile'">
          <div class="field">
            <label for="agent-task-select">选择真实任务</label>
            <select
              id="agent-task-select"
              v-model="selectedTaskId"
              data-testid="agent-task-select"
              :disabled="running"
            >
              <option value="" disabled>请选择任务</option>
              <option v-for="task in tasks" :key="task.id" :value="task.id">
                {{ task.title }} · {{ task.id.slice(0, 8) }} ·
                {{ formatTaskDate(task.created_at) }}
              </option>
            </select>
          </div>
          <button
            type="button"
            class="button primary"
            data-testid="run-agent-product_profile"
            :disabled="!canRun"
            :aria-busy="running"
            @click="runProductProfile"
          >
            {{ running ? "正在执行…" : "运行产品资料检查" }}
          </button>
          <p v-if="tasks.length === 0" class="field-help">
            请先在“新建任务”中创建任务。
          </p>
        </template>

        <p v-if="error" class="inline-alert error" role="alert">{{ error }}</p>
      </aside>
    </div>

    <section
      v-if="result"
      data-testid="agent-result"
      class="agent-result-panel"
      aria-live="polite"
    >
      <div class="product-card-heading">
        <div>
          <p class="mono product-sku">AgentResult</p>
          <h3>产品资料检查结果</h3>
        </div>
        <span
          class="status-pill"
          :class="{
            confirmed: result.status === 'succeeded',
            awaiting_confirmation:
              result.status === 'needs_confirmation' ||
              result.status === 'unavailable',
            failed: result.status === 'failed',
          }"
        >
          {{ runStatusLabel(result.status) }}
        </span>
      </div>
      <div class="result-metrics">
        <div>
          <span>产品数</span>
          <strong class="mono">{{ result.output.product_count ?? "—" }}</strong>
        </div>
        <div>
          <span>待确认项</span>
          <strong class="mono">{{ result.output.pending_count ?? "—" }}</strong>
        </div>
        <div>
          <span>执行模式</span>
          <strong class="mono">{{ result.output.execution_mode ?? "—" }}</strong>
        </div>
      </div>
      <ul v-if="result.pending_items.length" class="pending-list">
        <li v-for="item in result.pending_items" :key="item.product_id">
          <span class="mono">{{ item.sku }}</span>
          待补：{{ item.missing_fields.join("、") }}
        </li>
      </ul>
      <p v-else class="field-help">当前任务没有待确认项。</p>
    </section>

    <section data-testid="agent-run-list" class="agent-result-panel">
      <div class="product-card-heading">
        <div>
          <p class="mono product-sku">agent_runs</p>
          <h3>真实运行历史</h3>
        </div>
        <button
          type="button"
          class="text-button"
          :disabled="runsLoading || !selectedTaskId"
          @click="loadRuns"
        >
          刷新记录
        </button>
      </div>
      <p class="field-help">
        每次真实 dispatch 的终态都写入 SQLite；不展示 token 或费用。
      </p>

      <p v-if="runsError" class="inline-alert error" role="alert">
        {{ runsError }}
      </p>
      <p v-else-if="runsLoading" class="state-block compact">正在读取运行记录…</p>
      <p v-else-if="runs.length === 0" class="field-help">
        当前任务还没有 Agent 运行记录。
      </p>
      <div v-else class="run-list">
        <article
          v-for="run in runs"
          :key="run.run_id"
          data-testid="agent-run-row"
          :data-run-id="run.run_id"
          class="run-row"
        >
          <div>
            <strong class="mono">{{ run.capability_id }}</strong>
            <span class="mono run-id" :title="run.run_id">
              {{ run.run_id.slice(0, 12) }}
            </span>
          </div>
          <span
            class="status-pill"
            :class="{
              confirmed: run.status === 'succeeded',
              awaiting_confirmation:
                run.status === 'needs_confirmation' ||
                run.status === 'unavailable' ||
                run.status === 'running',
              failed: run.status === 'failed',
            }"
          >
            {{ runStatusLabel(run.status) }}
          </span>
          <time class="mono" :datetime="run.started_at">
            {{ formatRunTime(run.started_at) }}
          </time>
        </article>
      </div>
    </section>

    <div class="architecture-note">
      <h3>AgentArts 适配位置</h3>
      <p>
        未来可新增实现 <span class="mono">AgentExecutor</span> 的适配器，并在 registry
        注册。当前没有平台凭证、工作流导出或联调结果，因此不会显示为已集成。
      </p>
    </div>
  </section>
</template>
