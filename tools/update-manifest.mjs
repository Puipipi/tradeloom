#!/usr/bin/env node
/**
 * 重算 TradeLoom 安装清单里的业务文件哈希。
 *
 * 背景：应用启动时 installed-bootstrap.mjs 会校验 backend 每个文件的
 * bytes + SHA256，再校验整棵树的摘要。改了任何后端文件都必须跑这个脚本，
 * 否则应用拒绝启动（报「安装业务文件 hash 不匹配」）。
 *
 * 用法：
 *   node update-manifest.mjs           # 计算并写入
 *   node update-manifest.mjs --dry     # 只看差异，不写
 *
 * 规则：
 *   · 扫描 backend 下所有普通文件
 *   · 排除 __pycache__ / *.pyc（运行时生成）
 *   · 排除 data/sku、data/runtime（运行时数据，不能进清单）
 *   · 保留 data/samples（安装时自带的样例资料）
 */
import { readFileSync, writeFileSync, readdirSync, lstatSync, existsSync } from "node:fs";
import { createHash } from "node:crypto";
import { join, dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = dirname(fileURLToPath(import.meta.url));
const BACKEND = join(ROOT, "program", "app", "resources", "tradeloom", "backend");
const MANIFESTS = [
  join(ROOT, "program", "app", "resources", "tradeloom", "deployment.json"),
  join(ROOT, "deployment.json"),
];
const DRY = process.argv.includes("--dry");

const EXCLUDE = [
  /(^|\/)__pycache__\//,
  /\.pyc$/,
  /^data\/sku\//,
  /^data\/runtime\//,
];

function walk(dir, prefix = "", out = []) {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    const rel = prefix ? `${prefix}/${name}` : name;
    const info = lstatSync(full);
    if (info.isSymbolicLink()) throw new Error(`资源树不允许符号链接：${rel}`);
    if (info.isDirectory()) {
      if (EXCLUDE.some((re) => re.test(rel + "/"))) continue;
      walk(full, rel, out);
    } else if (info.isFile()) {
      if (EXCLUDE.some((re) => re.test(rel))) continue;
      const bytes = readFileSync(full);
      out.push({
        path: rel,
        bytes: bytes.length,
        sha256: createHash("sha256").update(bytes).digest("hex"),
      });
    }
  }
  return out;
}

/** 与 installed-bootstrap.mjs 里的 digestInventory 完全一致 */
function digestInventory(files) {
  const canonical = [...files]
    .sort((a, b) => a.path.localeCompare(b.path, "en"))
    .map((item) => `${item.path}\0${item.bytes}\0${item.sha256}\n`)
    .join("");
  return createHash("sha256").update(canonical, "utf8").digest("hex");
}

const fresh = walk(BACKEND);
if (!fresh.length) throw new Error("扫描不到任何文件，路径错了？");

console.log(`扫描到 ${fresh.length} 个文件`);

let changed = 0;
for (const file of MANIFESTS) {
  if (!existsSync(file)) {
    console.log(`跳过（不存在）：${file}`);
    continue;
  }
  const manifest = JSON.parse(readFileSync(file, "utf8"));
  const biz = manifest?.resources?.business;
  if (!biz?.files) throw new Error(`${file} 里找不到 resources.business.files`);

  const before = new Map(biz.files.map((f) => [f.path, f]));
  const after = new Map(fresh.map((f) => [f.path, f]));

  const added = [...after.keys()].filter((p) => !before.has(p));
  const removed = [...before.keys()].filter((p) => !after.has(p));
  const modified = [...after.keys()].filter(
    (p) => before.has(p) && before.get(p).sha256 !== after.get(p).sha256
  );

  console.log(`\n${file}`);
  console.log(`  文件数 ${biz.files.length} → ${fresh.length}`);
  console.log(`  总字节 ${biz.bytes} → ${fresh.reduce((s, f) => s + f.bytes, 0)}`);
  console.log(`  新增 ${added.length} 个${added.length ? "：" + added.join("、") : ""}`);
  console.log(`  修改 ${modified.length} 个${modified.length ? "：" + modified.join("、") : ""}`);
  if (removed.length) console.log(`  磁盘上已消失 ${removed.length} 个：${removed.join("、")}`);

  const oldDigest = biz.sha256;
  const newDigest = digestInventory(fresh);
  console.log(`  树摘要 ${oldDigest.slice(0, 12)}… → ${newDigest.slice(0, 12)}…`);

  if (added.length || modified.length || removed.length || oldDigest !== newDigest) {
    changed += 1;
    if (!DRY) {
      // 保持原清单的顺序（原有路径在前），新增的按路径排序追加，便于人工 diff
      const order = biz.files.map((f) => f.path).filter((p) => after.has(p));
      const extra = [...after.keys()].filter((p) => !before.has(p)).sort();
      const merged = [...order, ...extra].map((p) => after.get(p));
      biz.files = merged;
      biz.fileCount = merged.length;
      biz.bytes = merged.reduce((s, f) => s + f.bytes, 0);
      biz.sha256 = newDigest;
      writeFileSync(file, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");
      console.log("  已写入");
    } else {
      console.log("  （--dry，未写入）");
    }
  } else {
    console.log("  无变化");
  }
}

console.log(
  changed ? `\n完成，${changed} 份清单已更新。` : "\n完成，清单本来就是最新的。"
);
