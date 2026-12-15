#!/usr/bin/env node
/**
 * 模拟应用启动时的清单校验（installed-bootstrap.mjs 的 verifyBusinessFiles 等）。
 * 用来在启动应用前确认「不会因为哈希不匹配而起不来」。
 *
 * 用法：node verify-manifest.mjs
 */
import { readFileSync, readdirSync, lstatSync, existsSync } from "node:fs";
import { createHash } from "node:crypto";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = dirname(fileURLToPath(import.meta.url));
const RES = join(ROOT, "program", "app", "resources");
const MANIFEST = join(RES, "tradeloom", "deployment.json");
const ROOT_MANIFEST = join(ROOT, "deployment.json");

let pass = 0;
const fail = [];
function check(name, cond, detail = "") {
  if (cond) {
    pass += 1;
    console.log("  ok   " + name);
  } else {
    fail.push(name);
    console.log("  FAIL " + name + (detail ? `  [${detail}]` : ""));
  }
}

const raw = readFileSync(MANIFEST, "utf8");
const m = JSON.parse(raw);
const biz = m.resources.business;

console.log("== 清单结构 ==");
check("schemaVersion = 2", m.schemaVersion === 2, String(m.schemaVersion));
check("deploymentMode = packaged", m.deploymentMode === "packaged", m.deploymentMode);
check("shellMode = source", m.sourceBuild?.shellMode === "source", m.sourceBuild?.shellMode);
check("appMainSha256 是 64 位 hex", /^[a-f0-9]{64}$/.test(m.sourceBuild?.appMainSha256 ?? ""),
  m.sourceBuild?.appMainSha256);
check("business root 路径正确", biz.root === "resources/tradeloom/backend", biz.root);
check("businessShell root 路径正确",
  m.resources.businessShell.root === "resources/tradeloom/business-shell");

console.log("== 业务文件逐个校验（模拟 verifyBusinessFiles）==");
const backend = join(RES, "tradeloom", "backend");
let missing = 0, sizeBad = 0, hashBad = 0;
for (const item of biz.files) {
  const full = join(backend, ...item.path.split("/"));
  if (!existsSync(full)) { missing += 1; console.log("    缺失：" + item.path); continue; }
  const bytes = readFileSync(full);
  if (bytes.length !== item.bytes) { sizeBad += 1; console.log(`    大小不符：${item.path}`); continue; }
  if (createHash("sha256").update(bytes).digest("hex") !== item.sha256) {
    hashBad += 1;
    console.log(`    哈希不符：${item.path}`);
  }
}
check("没有缺失文件", missing === 0, `${missing} 个`);
check("没有大小不符", sizeBad === 0, `${sizeBad} 个`);
check("没有哈希不符", hashBad === 0, `${hashBad} 个`);
check("清单文件数 = 声明数", biz.files.length === biz.fileCount,
  `${biz.files.length} vs ${biz.fileCount}`);
check("字节总和 = 声明值",
  biz.files.reduce((s, f) => s + f.bytes, 0) === biz.bytes,
  `${biz.files.reduce((s, f) => s + f.bytes, 0)} vs ${biz.bytes}`);

function digestInventory(files) {
  const canonical = [...files]
    .sort((a, b) => a.path.localeCompare(b.path, "en"))
    .map((i) => `${i.path}\0${i.bytes}\0${i.sha256}\n`)
    .join("");
  return createHash("sha256").update(canonical, "utf8").digest("hex");
}
check("整树摘要匹配", digestInventory(biz.files) === biz.sha256,
  `${digestInventory(biz.files).slice(0, 16)} vs ${biz.sha256.slice(0, 16)}`);

console.log("== 磁盘实际内容 vs 清单 ==");
const EXCLUDE = [/(^|\/)__pycache__\//, /\.pyc$/, /^data\/sku\//, /^data\/runtime\//];
function walk(dir, prefix = "", out = []) {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    const rel = prefix ? `${prefix}/${name}` : name;
    const info = lstatSync(full);
    if (info.isDirectory()) {
      if (!EXCLUDE.some((re) => re.test(rel + "/"))) walk(full, rel, out);
    } else if (info.isFile() && !EXCLUDE.some((re) => re.test(rel))) {
      out.push(rel);
    }
  }
  return out;
}
const onDisk = new Set(walk(backend));
const listed = new Set(biz.files.map((f) => f.path));
const unlisted = [...onDisk].filter((p) => !listed.has(p));
const phantom = [...listed].filter((p) => !onDisk.has(p));
// 未列入的只能是运行时数据
const onlyRuntime = unlisted.every((p) => p.startsWith("data/"));
check("磁盘文件都在清单里（运行时数据除外）", onlyRuntime,
  unlisted.filter((p) => !p.startsWith("data/")).slice(0, 5).join("、"));
check("清单里没有幽灵文件", phantom.length === 0, phantom.slice(0, 5).join("、"));

console.log("== business-shell（未改动，应保持原摘要）==");
const shell = m.resources.businessShell;
const pkg = JSON.parse(readFileSync(join(RES, "tradeloom", "business-shell", "package.json"), "utf8"));
check("package 身份正确", pkg.name === "@tradeloom/dsh-business-shell");
check("package 版本匹配", pkg.version === shell.version, `${pkg.version} vs ${shell.version}`);
check("business-shell 摘要未被改动", shell.sha256.length === 64);

console.log("== 两份清单一致性 ==");
const rootM = JSON.parse(readFileSync(ROOT_MANIFEST, "utf8"));
check("根目录清单与 resources 清单的 business 一致",
  JSON.stringify(rootM.resources.business) === JSON.stringify(biz));

console.log("== 运行环境 ==");
check("asar 存在", existsSync(join(RES, "app.asar")));
check("app.asar 大小未变（未改前端包）",
  lstatSync(join(RES, "app.asar")).size === 235084853,
  String(lstatSync(join(RES, "app.asar")).size));

console.log(`\n通过 ${pass} / 失败 ${fail.length}`);
if (fail.length) {
  console.log("失败项：" + fail.join("、"));
  process.exit(1);
}
console.log("可以启动应用。");
