#!/usr/bin/env node
// 英语兔777词 · 网页最轻自动检查（Node 无依赖，同步700词 v2.22 并适配777口径，青灵）
//
// 用法：node tools/check-web.js
// 查什么（只读，不改任何文件）：
//   1. index.html 全部内联 <script> 语法（vm.Script 编译，等价 node --check）
//   2. 词库结构：777 词、26 天、id 不重复、必填字段齐全（只读校验，不改词库）
//   3. 存档导入解析冒烟：现行 JSON / RABBIT777_ 存档码 / 旧格式（旧字段名、
//      单词键、旧编号、wordMap、completedDays/dayProgress）/ 坏输入报错
//   4. 版本三处一致：index.html WEB_VERSION = version.json webVersion
//      = CHANGELOG.md 顶部版本号；下载/日志地址指向本仓库；
//      语音资源包配置齐全（777无 APK，不查 apk/webSha256 字段）
// 全部通过退出码 0，任一失败退出码 1 并逐条打印。
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..");
const indexPath = path.join(ROOT, "index.html");
const versionPath = path.join(ROOT, "version.json");
const changelogPath = path.join(ROOT, "CHANGELOG.md");

let passCount = 0;
const failures = [];
function check(name, cond, detail) {
  if (cond) {
    passCount++;
    console.log("  ✓ " + name);
  } else {
    failures.push(name + (detail ? "（" + detail + "）" : ""));
    console.log("  ✗ " + name + (detail ? "（" + detail + "）" : ""));
  }
}
function section(title) {
  console.log("\n" + title);
}

// ---------------------------------------------------------------------------
// 从内联脚本里按括号配平抽取一段代码（跳过字符串/注释/正则/模板字面量）。
// 抽不到就抛错让检查明确失败，不静默跳过。
// ---------------------------------------------------------------------------
function extractBalanced(src, startIdx, open, close) {
  if (src[startIdx] !== open) throw new Error("抽取起点不是 " + open);
  let depth = 0;
  let i = startIdx;
  let prevSig = ""; // 上一个有意义字符，用于区分正则与除法
  let prevWord = "";
  const templateStack = []; // 模板字面量 ${ 进入时的 depth，闭合的 } 不计数
  while (i < src.length) {
    const c = src[i];
    const next = src[i + 1] || "";
    // 注释
    if (c === "/" && next === "/") {
      const end = src.indexOf("\n", i);
      i = end === -1 ? src.length : end;
      continue;
    }
    if (c === "/" && next === "*") {
      const end = src.indexOf("*/", i + 2);
      if (end === -1) throw new Error("块注释未闭合");
      i = end + 2;
      continue;
    }
    // 字符串
    if (c === '"' || c === "'") {
      i++;
      while (i < src.length && src[i] !== c) {
        if (src[i] === "\\") i++;
        i++;
      }
      i++;
      prevSig = "x";
      prevWord = "";
      continue;
    }
    // 模板字面量
    if (c === "`") {
      i++;
      while (i < src.length) {
        if (src[i] === "\\") { i += 2; continue; }
        if (src[i] === "`") { i++; break; }
        if (src[i] === "$" && src[i + 1] === "{") {
          templateStack.push(depth);
          i += 2;
          break; // 回到代码模式，靠 templateStack 认闭合的 }
        }
        i++;
      }
      if (templateStack.length && src[i - 2] === "$") {
        // 刚进入 ${...}，继续代码扫描
      } else {
        prevSig = "x";
        prevWord = "";
      }
      continue;
    }
    // 正则字面量（前一个有意义字符表明这里不可能出现除法时）
    if (c === "/" && ("=({[,;:!&|?+-*%<>~^".includes(prevSig) ||
        ["return", "typeof", "case", "in", "of", "new", "delete", "void", "instanceof"].includes(prevWord))) {
      i++;
      let inClass = false;
      while (i < src.length) {
        if (src[i] === "\\") { i += 2; continue; }
        if (src[i] === "[") inClass = true;
        else if (src[i] === "]") inClass = false;
        else if (src[i] === "/" && !inClass) { i++; break; }
        else if (src[i] === "\n") throw new Error("正则字面量未闭合");
        i++;
      }
      while (i < src.length && /[a-z]/i.test(src[i])) i++; // flags
      prevSig = "x";
      prevWord = "";
      continue;
    }
    if (c === open) {
      depth++;
    } else if (c === close) {
      if (close === "}" && templateStack.length &&
          depth === templateStack[templateStack.length - 1]) {
        // 这是模板 ${ 的闭合，回到模板字面量模式继续扫
        templateStack.pop();
        i++;
        while (i < src.length) {
          if (src[i] === "\\") { i += 2; continue; }
          if (src[i] === "`") { i++; break; }
          if (src[i] === "$" && src[i + 1] === "{") {
            templateStack.push(depth);
            i += 2;
            break;
          }
          i++;
        }
        if (!templateStack.length) { prevSig = "x"; prevWord = ""; }
        continue;
      }
      depth--;
      if (depth === 0) return src.slice(startIdx, i + 1);
    }
    if (!/\s/.test(c)) {
      if (/[A-Za-z_$]/.test(c)) {
        prevWord = /[A-Za-z0-9_$]/.test(prevSig) ? prevWord + c : c;
      } else {
        prevWord = "";
      }
      prevSig = c;
    }
    i++;
  }
  throw new Error("括号未配平，抽取失败");
}

function extractArrayDecl(src, decl) {
  const at = src.indexOf(decl);
  if (at === -1) throw new Error("找不到 " + decl);
  const openAt = src.indexOf("[", at);
  return decl + extractBalanced(src, openAt, "[", "]") + ";";
}
function extractFunction(src, name) {
  const at = src.indexOf("function " + name + "(");
  if (at === -1) throw new Error("找不到 function " + name);
  const openAt = src.indexOf("{", at);
  return src.slice(at, openAt) + extractBalanced(src, openAt, "{", "}");
}

// ---------------------------------------------------------------------------
const htmlBuf = fs.readFileSync(indexPath);
const html = htmlBuf.toString("utf8");

// 1. 内联脚本语法
section("[1] 内联脚本语法");
const scriptBlocks = [];
{
  const re = /<script(?![^>]*\bsrc\s*=)[^>]*>([\s\S]*?)<\/script>/g;
  let m;
  while ((m = re.exec(html)) !== null) scriptBlocks.push(m[1]);
}
check("找到内联脚本块", scriptBlocks.length >= 1, "共 " + scriptBlocks.length + " 块");
scriptBlocks.forEach((code, idx) => {
  try {
    new vm.Script(code, { filename: "index.html#inline-script-" + (idx + 1) });
    check("内联脚本 #" + (idx + 1) + " 语法正确（" + code.split("\n").length + " 行）", true);
  } catch (e) {
    check("内联脚本 #" + (idx + 1) + " 语法正确", false, e.message);
  }
});
const mainScript = scriptBlocks.reduce((a, b) => (b.length > a.length ? b : a), "");

// 抽取词库 + 双键索引 + 存档解析器，在沙箱里跑冒烟（不碰 DOM）
let api = null;
try {
  const indexBlockStart = mainScript.indexOf("const CANONICAL_BY_ID");
  if (indexBlockStart === -1) throw new Error("找不到 CANONICAL_BY_ID 索引块");
  const resolveFn = extractFunction(mainScript, "resolveCanonicalWordId");
  const resolveAt = mainScript.indexOf("function resolveCanonicalWordId(");
  const indexBlock = mainScript.slice(indexBlockStart, resolveAt) + resolveFn;
  const sandboxCode = [
    extractArrayDecl(mainScript, "const PLAN_DAYS = "),
    extractArrayDecl(mainScript, "const VOCAB_DATA = "),
    indexBlock,
    extractFunction(mainScript, "universalImportParser"),
    "({ PLAN_DAYS, VOCAB_DATA, resolveCanonicalWordId, universalImportParser });",
  ].join("\n");
  const sandbox = {
    console,
    atob: (s) => Buffer.from(String(s), "base64").toString("binary"),
    escape,
    unescape,
  };
  api = new vm.Script(sandboxCode, { filename: "extracted-from-index.html" })
    .runInContext(vm.createContext(sandbox));
  check("词库/索引/存档解析器可抽取并运行", true);
} catch (e) {
  check("词库/索引/存档解析器可抽取并运行", false, e.message);
}

if (api) {
  // 2. 词库结构（只读校验）
  section("[2] 词库结构（777 词 / 26 天，只读）");
  const { PLAN_DAYS, VOCAB_DATA } = api;
  check("PLAN_DAYS 共 26 天", PLAN_DAYS.length === 26, "实际 " + PLAN_DAYS.length);
  check("PLAN_DAYS 天数 1..26 连续",
    PLAN_DAYS.every((d, i) => d.day === i + 1 && typeof d.title === "string" && d.title.length > 0));
  check("VOCAB_DATA 共 777 词", VOCAB_DATA.length === 777, "实际 " + VOCAB_DATA.length);
  const ids = new Set(VOCAB_DATA.map((w) => w.id));
  check("词条 id 不重复", ids.size === VOCAB_DATA.length,
    "唯一 " + ids.size + " / 共 " + VOCAB_DATA.length);
  const badField = VOCAB_DATA.filter((w) =>
    typeof w.id !== "string" || !w.id ||
    !Number.isInteger(w.day) || w.day < 1 || w.day > 26 ||
    typeof w.num !== "string" || !w.num ||
    typeof w.word !== "string" || !w.word.trim() ||
    typeof w.phonetic !== "string" ||
    typeof w.pos !== "string" ||
    typeof w.meaning !== "string" || !w.meaning.trim() ||
    typeof w.phrase !== "string" ||
    typeof w.derivatives !== "string" ||
    !Array.isArray(w.related_words) ||
    w.related_words.some((r) => !r || typeof r.word !== "string" || !r.word));
  check("每词必填字段齐全（id/day/num/word/phonetic/pos/meaning/phrase/derivatives/related_words）",
    badField.length === 0,
    badField.length ? "问题词条：" + badField.slice(0, 5).map((w) => w.id).join(",") : "");
  const perDay = new Map();
  VOCAB_DATA.forEach((w) => perDay.set(w.day, (perDay.get(w.day) || 0) + 1));
  check("26 天每天都有词",
    perDay.size === 26 && [...perDay.values()].every((n) => n > 0),
    [...perDay.entries()].map(([d, n]) => d + ":" + n).join(" "));

  // 3. 存档导入解析冒烟
  section("[3] 存档导入解析（现行 + 旧格式兼容）");
  const parse = api.universalImportParser;
  const has = (arr, id) => Array.isArray(arr) && arr.includes(id);
  function expectParse(name, input, assertFn) {
    try {
      const r = parse(input);
      check(name, !!assertFn(r), JSON.stringify(r && r.summary));
    } catch (e) {
      check(name, false, "抛错：" + e.message);
    }
  }
  function expectThrow(name, input) {
    try {
      parse(input);
      check(name, false, "未抛错");
    } catch (e) {
      check(name, true);
    }
  }

  // 现行格式（Schema v3 导出形状）
  const current = {
    app: "RABBIT777_VOCAB_CABIN", schemaVersion: 3,
    masteredIds: ["R-1"], stubbornIds: ["R-2"], wrongCounts: { "R-2": 3 },
    checkedTasks: { "1-0": true, "1-1": true },
    wordMap: { the: { id: "R-1", mastered: true, stubborn: false, wrongCount: 0 } },
    dayProgress: { "1": { tasks: [true, true, false], completed: false } },
    accent: "UK", quizSeconds: 4, batchReadRepeat: 3,
    batchReadSpeed: "fast", quizAutoSpeak: false,
  };
  expectParse("现行 JSON 备份解析", JSON.stringify(current), (r) =>
    has(r.masteredIds, "R-1") && has(r.stubbornIds, "R-2") &&
    r.wrongCounts["R-2"] === 3 &&
    r.checkedTasks["1-0"] === true && r.checkedTasks["1-1"] === true &&
    r.accent === "UK" && r.quizSeconds === 4 && r.batchReadRepeat === 3 &&
    r.batchReadSpeed === "fast" && r.quizAutoSpeak === false);
  // RABBIT777_ 存档码（与页面 generateAndCopySyncCode 同编码：UTF-8 → Base64）
  const syncCode = "RABBIT777_" + Buffer.from(JSON.stringify(current), "utf8").toString("base64");
  expectParse("RABBIT777_ 存档码解析", syncCode, (r) =>
    has(r.masteredIds, "R-1") && has(r.stubbornIds, "R-2") && r.summary.taskCheckCount === 2);
  // 旧格式：旧字段名 + 单词键 + 无横杠旧编号 + dayTasks 旧键
  expectParse("旧格式（mastered/mistakes/单词键/旧编号/dayTasks）",
    JSON.stringify({
      mastered: ["the", "R2"], mistakes: ["and"],
      wrongCounts: { "R-4": 5 },
      dayTasks: { day1_morning: true, day2_evening: true },
    }), (r) =>
      has(r.masteredIds, "R-1") && has(r.masteredIds, "R-2") &&
      has(r.stubbornIds, "R-4") && r.wrongCounts["R-4"] === 5 &&
      r.checkedTasks["1-0"] === true && r.checkedTasks["2-2"] === true);
  // 旧格式：{ data: {...} } 嵌套 + wordMap；已掌握且只有错次（未明确在错题本）
  // 不得被弹回错题本（v1.12 规则），明确 stubborn 的保留
  expectParse("旧格式（data 嵌套 + wordMap + 已掌握不弹回错题本）",
    JSON.stringify({ data: { wordMap: {
      the: { mastered: true, stubborn: false, wrongCount: 2 },
      be: { mastered: false, stubborn: true, wrongCount: 3 },
    } } }), (r) =>
      has(r.masteredIds, "R-1") && !has(r.stubbornIds, "R-1") &&
      has(r.stubbornIds, "R-2") && r.wrongCounts["R-2"] === 3);
  // 旧格式：completedDays 对象 + dayProgress
  expectParse("旧格式（completedDays/dayProgress 打卡）",
    JSON.stringify({
      completedDays: { "3": true },
      dayProgress: { "4": { tasks: [true, false, true], completed: false } },
    }), (r) =>
      r.checkedTasks["3-0"] && r.checkedTasks["3-1"] && r.checkedTasks["3-2"] &&
      r.checkedTasks["4-0"] && !r.checkedTasks["4-1"] && r.checkedTasks["4-2"]);
  // 旧备份缺偏好字段 → 默认值；未知 id 忽略不报错
  expectParse("旧备份缺字段走默认 + 未知 id 忽略",
    JSON.stringify({ masteredIds: ["ZZ-999", "notaword", "R-1"] }), (r) =>
      r.masteredIds.length === 1 && has(r.masteredIds, "R-1") &&
      r.accent === "US" && r.quizSeconds === 5 && r.batchReadRepeat === 1 &&
      r.batchReadSpeed === "fast" && r.quizAutoSpeak === true);
  // 前后带转发文字的 JSON 仍可截取解析
  expectParse("带前后缀文字的 JSON 截取解析",
    "这是我的备份：" + JSON.stringify({ masteredIds: ["R-1"] }) + "（完）",
    (r) => has(r.masteredIds, "R-1"));
  expectThrow("空输入报错", "");
  expectThrow("非备份文本报错", "hello world");
  expectThrow("损坏的存档码报错", "RABBIT777_!!!not-a-backup!!!");
}

// 4. 版本三处一致 + 本仓库地址 + 语音包配置（777无 APK）
section("[4] 版本一致性与语音包配置");
let version = null;
try {
  version = JSON.parse(fs.readFileSync(versionPath, "utf8"));
  check("version.json 是合法 JSON", true);
} catch (e) {
  check("version.json 是合法 JSON", false, e.message);
}
const webVersionMatches = [...html.matchAll(/const WEB_VERSION = "([^"]+)"/g)];
check("index.html 内嵌 WEB_VERSION 恰一处", webVersionMatches.length === 1,
  "实际 " + webVersionMatches.length + " 处");
const embedded = webVersionMatches.length ? webVersionMatches[0][1] : null;
const changelog = fs.readFileSync(changelogPath, "utf8");
const changelogTop = changelog.match(/^## v(\d+\.\d+)（/m);
check("CHANGELOG 顶部有版本号条目", !!changelogTop);
if (version && embedded && changelogTop) {
  check("三处版本号一致（WEB_VERSION / version.json / CHANGELOG 顶部 = v" + embedded + "）",
    version.webVersion === embedded && changelogTop[1] === embedded,
    "WEB_VERSION=" + embedded + " version.json=" + version.webVersion +
    " CHANGELOG=" + changelogTop[1]);
}
if (version) {
  const repoPrefix = "https://raw.githubusercontent.com/qingling231011/english-rabbit-777/";
  check("webDownloadUrl 指向本仓库",
    typeof version.webDownloadUrl === "string" && version.webDownloadUrl.startsWith(repoPrefix),
    String(version.webDownloadUrl));
  check("changelogUrl 指向本仓库",
    typeof version.changelogUrl === "string" && version.changelogUrl.startsWith(repoPrefix),
    String(version.changelogUrl));
  const vp = version.voicePack || {};
  check("语音资源包配置齐全（version/url/size/sha256）",
    typeof vp.version === "string" && vp.version.length > 0 &&
    typeof vp.url === "string" && vp.url.startsWith("https://github.com/qingling231011/english-rabbit-777/releases/download/") &&
    Number.isInteger(vp.size) && vp.size > 0 &&
    typeof vp.sha256 === "string" && /^[0-9a-f]{64}$/.test(vp.sha256));
}

console.log("\n结果：" + passCount + " 项通过，" + failures.length + " 项失败");
if (failures.length) {
  failures.forEach((f) => console.log("  失败：" + f));
  process.exit(1);
}
console.log("全部通过 ✓");
