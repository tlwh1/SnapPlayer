const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function extractFunctionSource(code, name) {
  const re = new RegExp(`(?:function ${name}|window\\.${name}\\s*=)\\s*`);
  const m = re.exec(code);
  assert.ok(m, `${name} not found in ui/app.js`);
  const start = m.index;
  const braceStart = code.indexOf("{", start);
  let depth = 0;
  let inSingle = false;
  let inDouble = false;
  let inTemplate = false;
  let escaped = false;
  for (let i = braceStart; i < code.length; i += 1) {
    const ch = code[i];
    if (escaped) { escaped = false; continue; }
    if (ch === "\\") { escaped = true; continue; }
    if (!inDouble && !inTemplate && ch === "'") inSingle = !inSingle;
    else if (!inSingle && !inTemplate && ch === '"') inDouble = !inDouble;
    else if (!inSingle && !inDouble && ch === "`") inTemplate = !inTemplate;
    else if (!inSingle && !inDouble && !inTemplate) {
      if (ch === "{") depth += 1;
      else if (ch === "}") {
        depth -= 1;
        if (depth === 0) {
          let end = i + 1;
          if (code[end] === ";") end += 1;
          return code.slice(start, end);
        }
      }
    }
  }
  throw new Error(`Unbalanced braces for ${name}`);
}

test("dev-reload verification distinguishes confirmed updates, server mismatches, launcher restarts, and runtime badges", () => {
  const appJs = fs.readFileSync(path.join(__dirname, "..", "ui", "app.js"), "utf8");
  const snippets = [
    extractFunctionSource(appJs, "formatRuntimeCodeRevisionText"),
    extractFunctionSource(appJs, "__snapVerifyDevReloadPayload"),
  ].join("\n;\n");
  const sandbox = { window: {} };
  vm.runInNewContext(snippets, sandbox);

  const okVerdict = sandbox.window.__snapVerifyDevReloadPayload(
    {
      message: "서버 재시작과 화면 새로고침으로 최신 코드를 적용했습니다.",
      serverChanged: true,
      launcherChanged: false,
      prevPid: 1111,
      nextUiRev: "a1b2c3d4",
      nextServerRev: "e5f6a7b8",
    },
    { pid: 2222, ui_rev: "a1b2c3d4", server_rev: "e5f6a7b8", server_restart_needed: false },
  );
  assert.equal(okVerdict.title, "코드 갱신 확인됨");
  assert.equal(okVerdict.isError, false);
  assert.match(okVerdict.body, /UI a1b2c3 · Server e5f6a7 · PID 1111→2222/);

  const mismatchVerdict = sandbox.window.__snapVerifyDevReloadPayload(
    { message: "새로고침", serverChanged: true, nextServerRev: "newrev12" },
    { pid: 1111, ui_rev: "a1b2c3d4", server_rev: "oldrev99", server_restart_needed: true },
  );
  assert.equal(mismatchVerdict.title, "서버 코드 불일치 감지");
  assert.equal(mismatchVerdict.isError, true);

  const launcherVerdict = sandbox.window.__snapVerifyDevReloadPayload(
    { message: "화면을 초기화했습니다.", launcherChanged: true, nextUiRev: "a1b2c3d4" },
    { pid: 1111, ui_rev: "a1b2c3d4", server_rev: "e5f6a7b8", server_restart_needed: false },
  );
  assert.equal(launcherVerdict.title, "화면 갱신 · 런처 재시작 필요");
  assert.equal(launcherVerdict.isError, true);

  const revClean = sandbox.formatRuntimeCodeRevisionText({
    ui_rev: "a1b2c3d4",
    server_rev: "e5f6a7b8",
    ui_reload_needed: false,
    server_restart_needed: false,
    launcher_restart_needed: false,
  });
  assert.equal(revClean, "UI a1b2c3 · Server e5f6a7 (최신 일치)");

  const revStale = sandbox.formatRuntimeCodeRevisionText({
    ui_rev: "a1b2c3d4",
    server_rev: "e5f6a7b8",
    ui_reload_needed: true,
    server_restart_needed: true,
    launcher_restart_needed: false,
  });
  assert.equal(revStale, "UI a1b2c3 · Server e5f6a7 (서버 재시작 필요 · 화면 새로고침 필요)");
});
