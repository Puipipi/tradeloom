const fs = require("node:fs");
const path = require("node:path");

const projectRoot = path.resolve(__dirname, "..");
const runtimeDir = path.join(projectRoot, "data", "runtime");
const csvPath = path.join(runtimeDir, "e2e-export.csv");
const screenshotPath = path.join(runtimeDir, "workbench-preview.png");

function loadPlaywright() {
  const candidates = [
    path.join(projectRoot, "frontend", "node_modules", "playwright"),
    path.resolve(projectRoot, "..", "tools", "pw", "node_modules", "playwright"),
  ];
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) return require(candidate);
  }
  return require("playwright");
}

async function main() {
  fs.mkdirSync(runtimeDir, { recursive: true });
  const { chromium } = loadPlaywright();
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    locale: "zh-CN",
    viewport: { width: 1440, height: 1000 },
    acceptDownloads: true,
  });
  const page = await context.newPage();
  const pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));

  try {
    await page.goto(
      process.env.WORKBENCH_URL || "http://localhost:5173",
      { waitUntil: "domcontentloaded", timeout: 30000 },
    );

    await page.getByTestId("nav-new").click();
    await page.getByTestId("load-demo").click();
    await page.getByTestId("task-detail").waitFor({ timeout: 15000 });

    await page.getByTestId("nav-agents").click();
    await page.getByTestId("agent-map").waitFor({ timeout: 15000 });
    await page.getByTestId("agent-node-product_profile").click();
    const selectedTaskId = await page
      .getByTestId("agent-task-select")
      .inputValue();
    if (!selectedTaskId) throw new Error("Agent 页没有恢复当前任务");
    await page.getByTestId("run-agent-product_profile").click();
    const agentResult = page.getByTestId("agent-result");
    await agentResult.waitFor({ timeout: 15000 });
    await agentResult.getByText("待确认项").waitFor();
    await agentResult.getByText("1").first().waitFor();
    const runRow = page.getByTestId("agent-run-row").first();
    await runRow.waitFor({ timeout: 15000 });
    const runId = await runRow.getAttribute("data-run-id");
    if (!runId) throw new Error("真实运行记录缺少 run_id");
    if (!page.url().endsWith(`#agents/${selectedTaskId}`)) {
      throw new Error("Agent 页 URL 没有保存 task_id");
    }

    await page.reload({ waitUntil: "domcontentloaded" });
    await page.getByTestId("agent-map").waitFor({ timeout: 15000 });
    if (
      (await page.getByTestId("agent-task-select").inputValue()) !==
      selectedTaskId
    ) {
      throw new Error("刷新后没有恢复同一个 task_id");
    }
    const persistedRun = page.locator(
      `[data-testid="agent-run-row"][data-run-id="${runId}"]`,
    );
    await persistedRun.waitFor({ timeout: 15000 });
    await persistedRun.getByText("待确认").waitFor();

    await page.getByTestId("agent-node-quotation").click();
    const nodeDetail = page.getByTestId("agent-node-detail");
    await nodeDetail.getByText("尚未接入").waitFor();
    await nodeDetail.getByText("不会执行").waitFor();

    await page.getByTestId("nav-tasks").click();
    await page
      .getByText("演示任务｜丝带与蝴蝶结资料整理", { exact: true })
      .first()
      .click();
    await page.getByTestId("task-detail").waitFor({ timeout: 15000 });
    await page.getByTestId("edit-DEMO-002").click();
    await page.getByTestId("material-input").fill("缎面织物");
    await page.getByTestId("save-product").click();
    await page.getByTestId("product-DEMO-002").getByText("资料齐全").waitFor();

    const confirmButton = page.getByTestId("confirm-task");
    await confirmButton.waitFor();
    if (await confirmButton.isDisabled()) {
      throw new Error("资料齐全后确认按钮仍为 disabled");
    }
    await confirmButton.click();
    await page.getByText("已确认", { exact: true }).first().waitFor();

    const downloadPromise = page.waitForEvent("download");
    await page.getByTestId("export-csv").click();
    const download = await downloadPromise;
    await download.saveAs(csvPath);

    const csv = fs.readFileSync(csvPath, "utf8");
    const header = csv.split(/\r?\n/, 1)[0].replace(/^\uFEFF/, "");
    if (header !== "sku,name,category,material,size,color,image_filename") {
      throw new Error(`CSV 表头不符合契约：${header}`);
    }
    if (
      !csv.includes(
        "DEMO-002,装饰蝴蝶结 香槟金,蝴蝶结,缎面织物,8cm,香槟金,DEMO-002.svg",
      )
    ) {
      throw new Error("CSV 缺少编辑确认后的 DEMO-002 数据");
    }

    await page.reload({ waitUntil: "domcontentloaded" });
    await page.getByTestId("task-detail").waitFor({ timeout: 15000 });
    await page.getByText("已确认", { exact: true }).first().waitFor();
    await page.screenshot({ path: screenshotPath, fullPage: true });

    await page.getByTestId("nav-tasks").click();
    await page.getByText("演示任务｜丝带与蝴蝶结资料整理", { exact: true }).first().waitFor();
    let delayedTaskRequest = false;
    await page.route(/\/api\/tasks\/[0-9a-f]+$/, async (route) => {
      if (!delayedTaskRequest && route.request().method() === "GET") {
        delayedTaskRequest = true;
        await new Promise((resolve) => setTimeout(resolve, 1500));
      }
      await route.continue();
    });
    const requestStarted = page.waitForRequest(
      (request) =>
        request.method() === "GET" &&
        /\/api\/tasks\/[0-9a-f]+$/.test(request.url()),
    );
    const responseFinished = page.waitForResponse(
      (response) =>
        response.request().method() === "GET" &&
        /\/api\/tasks\/[0-9a-f]+$/.test(response.url()),
    );
    await page
      .getByText("演示任务｜丝带与蝴蝶结资料整理", { exact: true })
      .first()
      .click();
    await requestStarted;
    await page.getByTestId("nav-agents").click();
    await page.getByTestId("agent-map").waitFor({ timeout: 15000 });
    await responseFinished;
    await page.waitForTimeout(100);
    if ((await page.getByTestId("task-detail").count()) !== 0) {
      throw new Error("过期的任务响应在切换 Agent 页后覆盖了当前路由");
    }
    await page.getByTestId("agent-map").waitFor();

    const taskAResponse = await page.request.post(
      "http://localhost:5173/api/tasks/demo",
    );
    const taskBResponse = await page.request.post(
      "http://localhost:5173/api/tasks/demo",
    );
    const taskA = await taskAResponse.json();
    const taskB = await taskBResponse.json();

    await page.getByTestId("nav-tasks").click();
    await page.getByTestId(`task-${taskA.id}`).waitFor();
    await page.getByTestId(`task-${taskB.id}`).waitFor();

    await page.evaluate((taskId) => {
      window.location.hash = `#agents/${taskId}`;
    }, taskA.id);
    await page.waitForFunction(
      (taskId) =>
        document.querySelector('[data-testid="agent-task-select"]')?.value ===
        taskId,
      taskA.id,
    );

    let delayDispatch = true;
    await page.route(
      `**/api/tasks/${taskA.id}/agents/product_profile`,
      async (route) => {
        if (delayDispatch) {
          delayDispatch = false;
          await new Promise((resolve) => setTimeout(resolve, 1500));
        }
        await route.continue();
      },
    );
    const dispatchStarted = page.waitForRequest(
      (request) =>
        request.method() === "POST" &&
        request.url().includes(
          `/api/tasks/${taskA.id}/agents/product_profile`,
        ),
    );
    const dispatchFinished = page.waitForResponse(
      (response) =>
        response.request().method() === "POST" &&
        response.url().includes(
          `/api/tasks/${taskA.id}/agents/product_profile`,
        ),
    );
    await page.getByTestId("run-agent-product_profile").click();
    await dispatchStarted;
    await page.evaluate((taskId) => {
      window.location.hash = `#agents/${taskId}`;
    }, taskB.id);
    await page.waitForFunction(
      (taskId) =>
        document.querySelector('[data-testid="agent-task-select"]')?.value ===
        taskId,
      taskB.id,
    );
    await dispatchFinished;
    await page.waitForTimeout(100);
    if ((await page.getByTestId("agent-result").count()) !== 0) {
      throw new Error("A 任务的 dispatch 结果泄漏到了 B 任务");
    }
    if ((await page.getByTestId("agent-run-row").count()) !== 0) {
      throw new Error("B 任务显示了其他任务的运行历史");
    }

    let delayRuns = true;
    await page.route(`**/api/tasks/${taskA.id}/runs`, async (route) => {
      if (delayRuns) {
        delayRuns = false;
        await new Promise((resolve) => setTimeout(resolve, 1500));
      }
      await route.continue();
    });
    const runsStarted = page.waitForRequest(
      (request) =>
        request.method() === "GET" &&
        request.url().includes(`/api/tasks/${taskA.id}/runs`),
    );
    const runsFinished = page.waitForResponse(
      (response) =>
        response.request().method() === "GET" &&
        response.url().includes(`/api/tasks/${taskA.id}/runs`),
    );
    await page.evaluate((taskId) => {
      window.location.hash = `#agents/${taskId}`;
    }, taskA.id);
    await runsStarted;
    await page.evaluate((taskId) => {
      window.location.hash = `#agents/${taskId}`;
    }, taskB.id);
    await page.waitForFunction(
      (taskId) =>
        document.querySelector('[data-testid="agent-task-select"]')?.value ===
        taskId,
      taskB.id,
    );
    await runsFinished;
    await page.waitForTimeout(100);
    if ((await page.getByTestId("agent-run-row").count()) !== 0) {
      throw new Error("A 任务的延迟运行历史泄漏到了 B 任务");
    }

    if (pageErrors.length > 0) {
      throw new Error(`页面运行错误：${pageErrors.join(" | ")}`);
    }
    console.log(`SMOKE_OK csv=${csvPath}`);
    console.log(`SMOKE_OK screenshot=${screenshotPath}`);
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(`SMOKE_FAILED: ${error.stack || error.message}`);
  process.exitCode = 1;
});
