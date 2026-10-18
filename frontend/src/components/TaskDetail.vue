<script setup lang="ts">
import { reactive, ref } from "vue";
import { api, errorMessage } from "../api";
import type { Product, ProductUpdate, TaskDetail } from "../types";

const props = defineProps<{
  task: TaskDetail;
}>();

const emit = defineEmits<{
  back: [];
  "task-updated": [task: TaskDetail];
}>();

interface EditForm {
  sku: string;
  name: string;
  category: string;
  material: string;
  size: string;
  color: string;
}

const editingId = ref<string | null>(null);
const busyProductId = ref<string | null>(null);
const confirming = ref(false);
const error = ref("");
const editForm = reactive<EditForm>({
  sku: "",
  name: "",
  category: "",
  material: "",
  size: "",
  color: "",
});

const statusLabel: Record<TaskDetail["status"], string> = {
  created: "已创建",
  awaiting_confirmation: "待确认",
  confirmed: "已确认",
  failed: "失败",
};

const fieldLabels: Record<keyof EditForm, string> = {
  sku: "货号",
  name: "名称",
  category: "品类",
  material: "材质",
  size: "尺寸",
  color: "颜色",
};

function beginEdit(product: Product) {
  editingId.value = product.id;
  error.value = "";
  editForm.sku = product.sku;
  editForm.name = product.name;
  editForm.category = product.category;
  editForm.material = product.material;
  editForm.size = product.size;
  editForm.color = product.color;
}

function cancelEdit() {
  editingId.value = null;
  error.value = "";
}

async function saveProduct(product: Product) {
  busyProductId.value = product.id;
  error.value = "";
  try {
    const update: ProductUpdate = { ...editForm };
    await api.updateProduct(product.id, update);
    editingId.value = null;
    emit("task-updated", await api.getTask(props.task.id));
  } catch (requestError) {
    error.value = errorMessage(requestError);
  } finally {
    busyProductId.value = null;
  }
}

async function confirmTask() {
  confirming.value = true;
  error.value = "";
  try {
    emit("task-updated", await api.confirmTask(props.task.id));
  } catch (requestError) {
    error.value = errorMessage(requestError);
  } finally {
    confirming.value = false;
  }
}
</script>

<template>
  <section data-testid="task-detail" class="task-detail">
    <div class="detail-heading">
      <div>
        <button type="button" class="text-button back-link" @click="$emit('back')">
          ← 返回任务列表
        </button>
        <div class="title-line">
          <h2>{{ task.title }}</h2>
          <span v-if="task.mode === 'demo'" class="tag demo-tag">演示模式</span>
          <span class="status-pill" :class="task.status">
            {{ statusLabel[task.status] }}
          </span>
        </div>
        <p>{{ task.product_count }} 个产品，{{ task.missing_count }} 个存在缺项。</p>
      </div>

      <div class="detail-actions">
        <button
          data-testid="confirm-task"
          type="button"
          class="button primary"
          :disabled="confirming || task.missing_count > 0 || task.status === 'confirmed'"
          :aria-busy="confirming"
          @click="confirmTask"
        >
          {{ confirming ? "正在确认…" : "确认全部资料" }}
        </button>
        <a
          data-testid="export-csv"
          class="button secondary"
          :class="{ disabled: task.status !== 'confirmed' }"
          :href="task.status === 'confirmed' ? `/api/tasks/${task.id}/export.csv` : undefined"
          :aria-disabled="task.status !== 'confirmed'"
          @click="task.status !== 'confirmed' && $event.preventDefault()"
        >
          导出 CSV
        </a>
      </div>
    </div>

    <div v-if="task.mode === 'demo'" class="inline-alert warning">
      当前使用演示资料，产品名称和图片仅用于功能演示。
    </div>

    <p v-if="error" class="inline-alert error" role="alert">{{ error }}</p>

    <div
      v-if="task.missing_count > 0"
      class="inline-alert warning"
      aria-live="polite"
    >
      尚有 {{ task.missing_count }} 个产品未补齐必填项，确认按钮暂不可用。
    </div>

    <div class="product-grid">
      <article
        v-for="product in task.products"
        :key="product.id"
        class="product-card"
        :data-testid="`product-${product.sku}`"
      >
        <div class="product-visual">
          <img
            v-if="product.image_url"
            :src="product.image_url"
            :alt="`${product.name} 的产品图片`"
          />
          <div v-else class="image-placeholder">
            <strong>缺少图片</strong>
            <span>{{ product.image_filename || "未填写文件名" }}</span>
          </div>
          <span class="file-chip mono">{{ product.image_filename || "无图片引用" }}</span>
        </div>

        <div class="product-body">
          <div class="product-card-heading">
            <div>
              <p class="mono product-sku">{{ product.sku }}</p>
              <h3>{{ product.name }}</h3>
            </div>
            <span
              v-if="product.missing_fields.length === 0"
              class="status-pill confirmed"
            >
              资料齐全
            </span>
            <span v-else class="status-pill awaiting_confirmation">
              {{ product.missing_fields.length }} 项待补
            </span>
          </div>

          <div v-if="editingId !== product.id" class="field-readout">
            <div><span>品类</span><strong>{{ product.category }}</strong></div>
            <div><span>材质</span><strong>{{ product.material || "未填写" }}</strong></div>
            <div><span>尺寸</span><strong>{{ product.size }}</strong></div>
            <div><span>颜色</span><strong>{{ product.color }}</strong></div>
          </div>

          <form
            v-else
            class="edit-grid"
            @submit.prevent="saveProduct(product)"
          >
            <div
              v-for="(label, field) in fieldLabels"
              :key="field"
              class="field"
            >
              <label :for="`${field}-${product.id}`">{{ label }}</label>
              <input
                :id="`${field}-${product.id}`"
                v-model="editForm[field]"
                :data-testid="field === 'material' ? 'material-input' : undefined"
                type="text"
              />
            </div>
            <div class="edit-actions">
              <button
                type="button"
                class="text-button"
                @click="cancelEdit"
              >
                取消
              </button>
              <button
                data-testid="save-product"
                type="submit"
                class="button primary small"
                :disabled="busyProductId === product.id"
              >
                {{ busyProductId === product.id ? "保存中…" : "保存修改" }}
              </button>
            </div>
          </form>

          <div v-if="product.missing_fields.length" class="missing-row">
            <span>待补：</span>
            <span
              v-for="field in product.missing_fields"
              :key="field"
              class="missing-chip"
            >
              {{ field }}
            </span>
          </div>

          <button
            v-if="editingId !== product.id"
            type="button"
            class="button secondary small"
            :data-testid="`edit-${product.sku}`"
            @click="beginEdit(product)"
          >
            编辑 {{ product.sku }}
          </button>
        </div>
      </article>
    </div>
  </section>
</template>
