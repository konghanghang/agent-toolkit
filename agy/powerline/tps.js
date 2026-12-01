#!/usr/bin/env node
"use strict";

// 使用 Node 内置 node:sqlite 只读解析当前活跃会话的 gen_metadata，计算官方精确 tok/s
const fs = require("fs");
const os = require("os");
const path = require("path");
const { pathToFileURL } = require("url");

const CONVERSATIONS_DIR = path.join(os.homedir(), ".gemini", "antigravity-cli", "conversations");
const MAX_IDLE_MS = 60 * 60 * 1000;

function loadSqlite() {
  const origEmit = process.emitWarning;
  process.emitWarning = (warning, ...rest) => {
    const msg = typeof warning === "string" ? warning : warning?.message || "";
    if (/sqlite/i.test(msg)) return;
    return origEmit.call(process, warning, ...rest);
  };
  try {
    return require("node:sqlite");
  } catch {
    return null;
  } finally {
    process.emitWarning = origEmit;
  }
}

function isFile(filePath) {
  try {
    return fs.statSync(filePath).isFile();
  } catch {
    return false;
  }
}

function findLatestConversationDb() {
  let entries;
  try {
    entries = fs.readdirSync(CONVERSATIONS_DIR, { withFileTypes: true });
  } catch {
    return null;
  }

  const wals = new Set(entries.filter((e) => e.name.endsWith(".db-wal")).map((e) => e.name));
  let newestPath = null;
  let newestMtime = 0;

  for (const entry of entries) {
    if (!entry.isFile() || !entry.name.endsWith(".db")) continue;
    const dbPath = path.join(CONVERSATIONS_DIR, entry.name);
    try {
      let mtime = fs.statSync(dbPath).mtimeMs;
      if (wals.has(`${entry.name}-wal`)) {
        try {
          mtime = Math.max(mtime, fs.statSync(`${dbPath}-wal`).mtimeMs);
        } catch {
          // 忽略并发消失的 wal 文件
        }
      }
      if (mtime > newestMtime) {
        newestMtime = mtime;
        newestPath = dbPath;
      }
    } catch {
      // 忽略并发删除的 db 文件
    }
  }

  if (!newestPath || Date.now() - newestMtime > MAX_IDLE_MS) {
    return null;
  }
  return newestPath;
}

function safeNonNeg(val) {
  return val >= 0n && val <= BigInt(Number.MAX_SAFE_INTEGER) ? Number(val) : null;
}

function readVarint(bytes, off) {
  let val = 0n;
  let shift = 0n;
  while (off < bytes.length) {
    const b = bytes[off++];
    if (shift === 63n && b > 1) return null;
    val |= BigInt(b & 0x7f) << shift;
    if ((b & 0x80) === 0) return { val, next: off };
    shift += 7n;
    if (shift > 63n) return null;
  }
  return null;
}

function scanProto(bytes, onField) {
  let off = 0;
  while (off < bytes.length) {
    const key = readVarint(bytes, off);
    if (!key) return false;
    off = key.next;
    const field = Number(key.val >> 3n);
    const wire = Number(key.val & 7n);
    if (field <= 0 || !Number.isSafeInteger(field)) return false;
    if (wire === 0) {
      const v = readVarint(bytes, off);
      if (!v) return false;
      off = v.next;
      onField(field, 0, v.val, null);
    } else if (wire === 1 || wire === 5) {
      const step = wire === 1 ? 8 : 4;
      if (off + step > bytes.length) return false;
      off += step;
    } else if (wire === 2) {
      const len = readVarint(bytes, off);
      const size = len ? safeNonNeg(len.val) : null;
      if (!len || size === null || len.next + size > bytes.length) return false;
      off = len.next;
      onField(field, 2, null, bytes.subarray(off, off + size));
      off += size;
    } else {
      return false;
    }
  }
  return true;
}

function decodeDuration(bytes) {
  let seconds = 0;
  let nanos = 0;
  let valid = true;
  const ok = scanProto(bytes, (field, wire, val) => {
    if (wire !== 0 || val === null || (field !== 1 && field !== 2)) return;
    const n = safeNonNeg(val);
    if (n === null) {
      valid = false;
      return;
    }
    if (field === 1) seconds = n;
    else nanos = n;
  });
  return ok && valid && nanos < 1_000_000_000 ? seconds + nanos / 1e9 : null;
}

// gen_metadata: f1 -> f4 (f3=output), f11 (TTFT Duration), f12 (gen Duration)
function decodeGenSpeed(bytes) {
  if (!bytes || !bytes.length) return null;
  let inner = null;
  if (!scanProto(bytes, (f, w, _v, s) => { if (f === 1 && w === 2 && s) inner = s; }) || !inner) {
    return null;
  }

  let usage = null;
  let ttftBuf = null;
  let genBuf = null;
  if (!scanProto(inner, (f, w, _v, s) => {
    if (w !== 2 || !s) return;
    if (f === 4) usage = s;
    else if (f === 11) ttftBuf = s;
    else if (f === 12) genBuf = s;
  }) || !usage) {
    return null;
  }

  let outputTokens = 0;
  let valid = true;
  if (!scanProto(usage, (f, w, v) => {
    if (f !== 3) return;
    const n = w === 0 && v !== null ? safeNonNeg(v) : null;
    if (n === null) {
      valid = false;
      return;
    }
    outputTokens = n;
  }) || !valid || outputTokens <= 0) {
    return null;
  }

  const ttft = ttftBuf ? decodeDuration(ttftBuf) : null;
  const gen = genBuf ? decodeDuration(genBuf) : null;
  if (ttft === null || gen === null || ttft <= 0 || ttft > 600 || gen <= 0) {
    return null;
  }

  const totalSec = ttft + gen;
  if (totalSec < 0.25) return null;
  const tps = outputTokens / totalSec;
  return Number.isFinite(tps) && tps > 0 && tps <= 5000 ? tps : null;
}

function readLatestTps(sqlite, dbPath) {
  const hasWal = isFile(`${dbPath}-wal`);
  const hasShm = isFile(`${dbPath}-shm`);
  if (hasWal !== hasShm) return null;

  const target = hasWal ? dbPath : `${pathToFileURL(dbPath).href}?immutable=1`;
  let db;
  try {
    db = new sqlite.DatabaseSync(target, { readOnly: true });
    const rows = db.prepare("SELECT data FROM gen_metadata ORDER BY idx DESC LIMIT 20").all();
    for (const row of rows) {
      if (row && row.data instanceof Uint8Array) {
        const tps = decodeGenSpeed(row.data);
        if (tps !== null) return tps;
      }
    }
  } catch {
    return null;
  } finally {
    try {
      db?.close();
    } catch {
      // 忽略关闭异常
    }
  }
  return null;
}

function main() {
  const sqlite = loadSqlite();
  if (!sqlite?.DatabaseSync) return;

  const dbPath = findLatestConversationDb();
  if (!dbPath) return;

  const tps = readLatestTps(sqlite, dbPath);
  if (tps === null) return;

  const formatted = tps < 10 ? tps.toFixed(1) : String(Math.round(tps));
  process.stdout.write(`${formatted} t/s`);
}

main();
