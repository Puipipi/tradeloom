<script setup lang="ts">
import type { TaskSummary } from "../types";

defineProps<{
  tasks: TaskSummary[];
  loading: boolean;
}>();

defineEmits<{
  select: [id: string];
  create: [];
  refresh: [];
}>();

const statusLabel: Record<TaskSummary["status"], string> = {
  created: "已创建",
  awaiting_confirmation: "待确认",
  confirmed: "已确认",
  failed: "失败",
};

function formatDate(value: string): string {
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(value));
}
</script>

<template>
  <section class="panel">
    <div class="panel-heading">
      <div>
        <h2>产品资料任务</h2>
        <p>按任务核对产品字段、图片引用和导出条件。</p>
      </div>
      <div class="button-row">
        <button type="button" class="button secondary" @click="$emit('refresh')">
          刷新
        </button>
        <button type="button" class="button primary" @click="$emit('create')">
          新建任务
        </button>
      </div>
    </div>

    <div v-if="loading" class="state-block" aria-live="polite">
      正在读取任务…
    </div>

    <div v-else-if="tasks.length === 0" class="empty-state">
      <h3>还没有任务</h3>
      <p>可以先加载演示资料，确认产品字段后再导出 CSV。</p>
      <button type="button" class="button primary" @click="$emit('create')">
        创建第一个任务
      </button>
    </div>

    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th scope="col">任务</th>
            <th scope="col">状态</th>
            <th scope="col">产品</th>
            <th scope="col">待确认</th>
            <th scope="col">更新时间</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="task in tasks" :key="task.id" :data-testid="`task-${task.id}`">
            <td>
              <button
                type="button"
                class="task-link"
                @click="$emit('select', task.id)"
              >
                {{ task.title }}
              </button>
              <span v-if="task.mode === 'demo'" class="tag demo-tag">演示</span>
            </td>
            <td>
              <span class="status-pill" :class="task.status">
                {{ statusLabel[task.status] }}
              </span>
            </td>
            <td class="mono">{{ task.product_count }}</td>
            <td class="mono">{{ task.missing_count }}</td>
            <td class="mono">{{ formatDate(task.updated_at) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>
