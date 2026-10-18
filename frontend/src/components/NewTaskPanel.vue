<script setup lang="ts">
import { ref } from "vue";
import { api, errorMessage } from "../api";
import type { TaskDetail } from "../types";

const emit = defineEmits<{
  created: [task: TaskDetail];
}>();

const title = ref("");
const csvFile = ref<File | null>(null);
const imageFiles = ref<File[]>([]);
const busy = ref(false);
const error = ref("");

function handleImages(event: Event) {
  const target = event.target as HTMLInputElement;
  imageFiles.value = Array.from(target.files ?? []);
}

async function createDemo() {
  busy.value = true;
  error.value = "";
  try {
    emit("created", await api.createDemoTask());
  } catch (requestError) {
    error.value = errorMessage(requestError);
  } finally {
    busy.value = false;
  }
}

async function submitUpload() {
  if (!csvFile.value) {
    error.value = "请选择 UTF-8 CSV 商品表。";
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    const task = await api.createUploadTask(
      title.value,
      csvFile.value,
      imageFiles.value,
    );
    emit("created", task);
  } catch (requestError) {
    error.value = errorMessage(requestError);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <section class="panel">
    <div class="panel-heading">
      <div>
        <h2>新建产品资料任务</h2>
        <p>上传 CSV 与图片，或先使用丝带、蝴蝶结演示资料走通流程。</p>
      </div>
    </div>

    <div class="demo-callout">
      <div>
        <span class="tag demo-tag">演示数据</span>
        <h3>丝带与蝴蝶结资料确认</h3>
        <p>
          演示任务会故意留一个材质缺项。图片只按文件名去扩展名后与货号精确匹配，不做视觉识别。
        </p>
      </div>
      <button
        data-testid="load-demo"
        type="button"
        class="button primary"
        :disabled="busy"
        @click="createDemo"
      >
        {{ busy ? "正在创建…" : "加载演示任务" }}
      </button>
    </div>

    <form class="upload-form" @submit.prevent="submitUpload">
      <div class="form-grid">
        <div class="field">
          <label for="task-title">任务标题</label>
          <input
            id="task-title"
            v-model="title"
            type="text"
            placeholder="例如：秋季丝带样品整理"
            maxlength="120"
            required
          />
        </div>

        <div class="field">
          <label for="products-csv">商品表 CSV</label>
          <input
            id="products-csv"
            type="file"
            accept=".csv,text/csv"
            required
            @change="csvFile = ($event.target as HTMLInputElement).files?.[0] ?? null"
          />
          <small>
            表头：sku,name,category,material,size,color,image_filename
          </small>
        </div>

        <div class="field field-wide">
          <label for="product-images">产品图片（可选）</label>
          <input
            id="product-images"
            type="file"
            accept="image/png,image/jpeg,image/webp,image/gif,image/svg+xml"
            multiple
            @change="handleImages"
          />
          <small>
            只匹配文件名去扩展名后与货号完全相同的图片；未匹配的产品会列为缺项。
          </small>
        </div>
      </div>

      <p v-if="error" class="inline-alert error" role="alert">{{ error }}</p>

      <button
        type="submit"
        class="button primary"
        :disabled="busy"
        :aria-busy="busy"
      >
        {{ busy ? "正在导入…" : "上传并检查资料" }}
      </button>
    </form>
  </section>
</template>
