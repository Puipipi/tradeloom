<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { api, errorMessage } from "./api";
import AgentPanel from "./components/AgentPanel.vue";
import NewTaskPanel from "./components/NewTaskPanel.vue";
import TaskDetailPanel from "./components/TaskDetail.vue";
import TaskList from "./components/TaskList.vue";
import type { TaskDetail, TaskSummary } from "./types";

type View = "tasks" | "new" | "agents";

const view = ref<View>("tasks");
const tasks = ref<TaskSummary[]>([]);
const selectedTask = ref<TaskDetail | null>(null);
const loadingTasks = ref(false);
const taskError = ref("");
const apiOnline = ref<boolean | null>(null);
const agentTaskId = ref<string | null>(null);
let taskLoadSequence = 0;

const pageTitle = computed(() => {
  if (selectedTask.value) return "产品资料确认";
  if (view.value === "new") return "新建任务";
  if (view.value === "agents") return "Agent 能力接口";
  return "任务列表";
});

async function loadTasks() {
  loadingTasks.value = true;
  taskError.value = "";
  try {
    tasks.value = await api.listTasks();
  } catch (error) {
    taskError.value = errorMessage(error);
  } finally {
    loadingTasks.value = false;
  }
}

async function loadTask(id: string) {
  const sequence = ++taskLoadSequence;
  const expectedHash = `#task/${id}`;
  view.value = "tasks";
  taskError.value = "";
  try {
    const task = await api.getTask(id);
    if (
      sequence !== taskLoadSequence ||
      window.location.hash !== expectedHash
    ) {
      return;
    }
    selectedTask.value = task;
  } catch (error) {
    if (
      sequence !== taskLoadSequence ||
      window.location.hash !== expectedHash
    ) {
      return;
    }
    selectedTask.value = null;
    taskError.value = errorMessage(error);
  }
}

function setHash(hash: string) {
  if (window.location.hash !== hash) {
    window.location.hash = hash;
  }
}

function showTasks() {
  taskLoadSequence += 1;
  selectedTask.value = null;
  agentTaskId.value = null;
  view.value = "tasks";
  setHash("#tasks");
  void loadTasks();
}

function showCreate() {
  taskLoadSequence += 1;
  selectedTask.value = null;
  agentTaskId.value = null;
  view.value = "new";
  setHash("#new");
}

function showAgents() {
  taskLoadSequence += 1;
  selectedTask.value = null;
  agentTaskId.value = null;
  view.value = "agents";
  setHash("#agents");
}

function openTask(id: string) {
  agentTaskId.value = null;
  const target = `#task/${id}`;
  if (window.location.hash === target) {
    void loadTask(id);
  } else {
    setHash(target);
  }
}

function handleCreated(task: TaskDetail) {
  selectedTask.value = task;
  view.value = "tasks";
  setHash(`#task/${task.id}`);
  void loadTasks();
}

function handleTaskUpdated(task: TaskDetail) {
  selectedTask.value = task;
  void loadTasks();
}

function setAgentTask(id: string) {
  if (!id) return;
  agentTaskId.value = id;
  setHash(`#agents/${id}`);
}

async function applyHash() {
  const hash = window.location.hash.replace(/^#/, "");
  if (hash.startsWith("task/")) {
    await loadTask(hash.slice("task/".length));
    return;
  }
  taskLoadSequence += 1;
  selectedTask.value = null;
  if (hash === "new") {
    view.value = "new";
  } else if (hash === "agents" || hash.startsWith("agents/")) {
    agentTaskId.value = hash.startsWith("agents/")
      ? hash.slice("agents/".length)
      : null;
    view.value = "agents";
  } else {
    view.value = "tasks";
  }
}

onMounted(async () => {
  window.addEventListener("hashchange", applyHash);
  try {
    const health = await api.health();
    apiOnline.value = health.status === "ok";
  } catch {
    apiOnline.value = false;
  }
  await Promise.all([loadTasks(), applyHash()]);
});

onBeforeUnmount(() => {
  window.removeEventListener("hashchange", applyHash);
});
</script>

<template>
  <div class="app-shell">
    <aside class="sidebar" aria-label="主导航">
      <a class="brand" href="#tasks" @click.prevent="showTasks">
        <span class="brand-mark" aria-hidden="true">TL</span>
        <span>
          <strong>TradeLoom</strong>
          <small>织贸工作台</small>
        </span>
      </a>

      <nav class="main-nav">
        <button
          data-testid="nav-tasks"
          :class="{ active: view === 'tasks' }"
          type="button"
          @click="showTasks"
        >
          任务列表
        </button>
        <button
          data-testid="nav-new"
          :class="{ active: view === 'new' }"
          type="button"
          @click="showCreate"
        >
          新建任务
        </button>
        <button
          data-testid="nav-agents"
          :class="{ active: view === 'agents' }"
          type="button"
          @click="showAgents"
        >
          Agent 能力
        </button>
      </nav>

      <div class="sidebar-note">
        <span class="mode-dot" aria-hidden="true"></span>
        <div>
          <strong>本地演示模式</strong>
          <p>AgentArts 尚未配置，当前只运行本地产品资料执行器。</p>
        </div>
      </div>
    </aside>

    <div class="workspace">
      <header class="topbar">
        <div>
          <p class="eyebrow">产品资料整理</p>
          <h1>{{ pageTitle }}</h1>
        </div>
        <div class="runtime-status" aria-live="polite">
          <span
            class="connection-dot"
            :class="{ online: apiOnline === true, offline: apiOnline === false }"
            aria-hidden="true"
          ></span>
          <span v-if="apiOnline === true">后端已连接</span>
          <span v-else-if="apiOnline === false">后端未连接</span>
          <span v-else>正在检查连接</span>
        </div>
      </header>

      <main class="content-area">
        <div v-if="taskError" class="inline-alert error" role="alert">
          {{ taskError }}
          <button type="button" class="text-button" @click="loadTasks">
            重试
          </button>
        </div>

        <TaskDetailPanel
          v-if="selectedTask"
          :task="selectedTask"
          @back="showTasks"
          @task-updated="handleTaskUpdated"
        />

        <NewTaskPanel
          v-else-if="view === 'new'"
          @created="handleCreated"
        />

        <AgentPanel
          v-else-if="view === 'agents'"
          :tasks="tasks"
          :initial-task-id="agentTaskId"
          @task-selected="setAgentTask"
        />

        <TaskList
          v-else
          :tasks="tasks"
          :loading="loadingTasks"
          @select="openTask"
          @create="showCreate"
          @refresh="loadTasks"
        />
      </main>
    </div>
  </div>
</template>
