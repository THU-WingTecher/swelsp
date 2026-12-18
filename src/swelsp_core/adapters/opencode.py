"""OpenCode adapter renderer."""
from __future__ import annotations

import json
from pathlib import Path

from ..spec import OPENCODE_PUBLIC_TOOL_NAMES, public_tool_metadata

RETIRED_TOOL_FILES = {
    "read_symbol.ts",
    "read_symbol_definition.ts",
    "get_file_outline.ts",
    "outline_file.ts",
    "find_file_by_name.ts",
    "find_symbol_references.ts",
    "find_files_by_name.ts",
    "find_related_codes.ts",
    "find_related_test_codes.ts",
    "call_graph.ts",
    "trace_callers.ts",
    "trace_callees.ts",
    "trace_analysis.ts",
    "edit_symbol.ts",
    "replace_in_file.ts",
}


def _ts_string(value: str) -> str:
    return json.dumps(value)


def _schema_expr(prop: dict, required: bool) -> str:
    typ = prop.get("type")
    if "enum" in prop:
        expr = f"tool.schema.enum({json.dumps(prop['enum'])})"
    elif typ == "boolean":
        expr = "tool.schema.boolean()"
    elif typ == "integer":
        expr = "tool.schema.number()"
    else:
        expr = "tool.schema.string()"
    if not required:
        expr += ".optional()"
    desc = prop.get("description")
    if desc:
        expr += f".describe({_ts_string(str(desc))})"
    return expr


def render_tool(name: str, description: str, input_schema: dict, *, repo_root: Path, python: str) -> str:
    required = set(input_schema.get("required") or [])
    props = input_schema.get("properties") or {}
    arg_lines = []
    for prop_name, prop in props.items():
        arg_lines.append(f"    {prop_name}: {_schema_expr(prop, prop_name in required)},")
    args_block = "\n".join(arg_lines)
    return f'''import {{ tool }} from "@opencode-ai/plugin"
import {{ spawn }} from "node:child_process"

const PYTHON = {json.dumps(python)}
const REPO_ROOT = {json.dumps(str(repo_root))}

function swelspEnv(cwd?: string): NodeJS.ProcessEnv {{
  return {{
    ...process.env,
    PYTHONPATH: REPO_ROOT + (process.env.PYTHONPATH ? ":" + process.env.PYTHONPATH : ""),
    SERENA_CWD: cwd || process.env.SERENA_CWD || process.cwd(),
    SWE_PLAYGROUND_ROOT: process.env.SWE_PLAYGROUND_ROOT || "/path/to/swe-playground",
    SWELSP_DATA_ROOT: process.env.SWELSP_DATA_ROOT || process.env.SWE_PLAYGROUND_ROOT || "/path/to/swe-playground",
    PYTHONNOUSERSITE: "1",
  }}
}}

async function call(toolName: string, args: any, cwd: string): Promise<string> {{
  return await new Promise((resolve) => {{
    const child = spawn(PYTHON, ["-m", "swelsp_core.cli", "call", toolName], {{
      cwd,
      env: swelspEnv(cwd),
      stdio: ["pipe", "pipe", "pipe"],
    }})
    const chunks: Buffer[] = []
    const errs: Buffer[] = []
    child.stdout.on("data", (c) => chunks.push(c))
    child.stderr.on("data", (c) => errs.push(c))
    child.on("close", () => {{
      const out = Buffer.concat(chunks).toString("utf8")
      const err = Buffer.concat(errs).toString("utf8")
      resolve(out + (err ? "\\n--- stderr ---\\n" + err : ""))
    }})
    child.stdin.write(JSON.stringify(args || {{}}))
    child.stdin.end()
  }})
}}

export default tool({{
  description: {_ts_string(description)},
  args: {{
{args_block}
  }},
  async execute(args, ctx) {{
    return await call({_ts_string(name)}, args, ctx.directory)
  }},
}})
'''


def render_read_tool(*, repo_root: Path, python: str) -> str:
    template = r'''import { tool } from "@opencode-ai/plugin"
import { spawn, spawnSync } from "node:child_process"
import fs from "node:fs"
import path from "node:path"

const PYTHON = __PYTHON__
const REPO_ROOT = __REPO_ROOT__

const CODE_EXTENSIONS = new Set([
  ".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
  ".go", ".rs", ".rb", ".java", ".kt", ".scala", ".c", ".cc",
  ".cpp", ".cxx", ".h", ".hpp",
])
const CONFIG_NAMES = new Set([
  "setup.py", "conftest.py", "pyproject.toml", "tox.ini", "pytest.ini",
  "package.json", "tsconfig.json", "Cargo.toml", "go.mod",
])
const TEST_RE = /(^|\/)(tests?|__tests__)(\/|$)|(^|\/)(test_[^/]+|[^/]+_test\.py|[^/]+\.(test|spec)\.(js|jsx|ts|tsx))$/i
const MAX_SYMBOL_CHARS = Number(process.env.SWELSP_READ_MAX_SYMBOL_CHARS || "6000")
const MAX_TOTAL_SYMBOL_CHARS = Number(process.env.SWELSP_READ_MAX_TOTAL_SYMBOL_CHARS || "12000")
const MIN_LINES = Number(process.env.SWELSP_READ_MIN_LINES || "1")
const TOOL_PREFIX = process.env.SWELSP_READ_TOOL_PREFIX || ""

function swelspEnv(cwd) {
  return {
    ...process.env,
    PYTHONPATH: REPO_ROOT + (process.env.PYTHONPATH ? ":" + process.env.PYTHONPATH : ""),
    SERENA_CWD: cwd || process.env.SERENA_CWD || process.cwd(),
    SWE_PLAYGROUND_ROOT: process.env.SWE_PLAYGROUND_ROOT || "/path/to/swe-playground",
    SWELSP_DATA_ROOT: process.env.SWELSP_DATA_ROOT || process.env.SWE_PLAYGROUND_ROOT || "/path/to/swe-playground",
    PYTHONNOUSERSITE: "1",
  }
}

function numberOrNull(value) {
  if (value === undefined || value === null || value === "") return null
  const n = Number(value)
  return Number.isSafeInteger(n) ? n : null
}

function parseInput(args, cwd) {
  const filePath = String(args?.filePath ?? args?.file_path ?? "").trim()
  if (!filePath || filePath.includes("\0")) return null
  const root = path.resolve(cwd || process.cwd())
  const absolutePath = path.isAbsolute(filePath) ? path.resolve(filePath) : path.resolve(root, filePath)
  let rel = path.relative(root, absolutePath)
  if (!rel || rel.startsWith(".." + path.sep) || path.isAbsolute(rel)) return null
  let stat
  try { stat = fs.statSync(absolutePath) } catch { return null }
  if (!stat.isFile()) return null

  const offset = numberOrNull(args?.offset)
  const limit = numberOrNull(args?.limit)
  if (offset !== null && offset < 1) return null
  if (limit !== null && limit < 1) return null
  const startLine = offset || 1
  const endLine = limit === null ? null : startLine + limit - 1
  return {
    cwd: root,
    absolutePath,
    relativePath: rel.split(path.sep).join("/"),
    offset,
    limit,
    startLine,
    endLine,
  }
}

function isSemanticCandidate(parsed, lineCount) {
  if (process.env.SWELSP_READ_OVERRIDE_DISABLED === "1") return false
  const ext = path.extname(parsed.relativePath).toLowerCase()
  if (!CODE_EXTENSIONS.has(ext)) return false
  const base = path.basename(parsed.relativePath)
  if (CONFIG_NAMES.has(base)) return false
  if (TEST_RE.test(parsed.relativePath)) return false
  if (lineCount !== null && lineCount < MIN_LINES) return false
  return true
}

function readLines(parsed) {
  const text = fs.readFileSync(parsed.absolutePath, "utf8")
  const lines = text.split(/\r?\n/)
  const start = Math.max(1, parsed.startLine || 1)
  const end = Math.min(
    lines.length,
    parsed.endLine || lines.length,
  )
  const width = String(Math.max(end, 1)).length
  const out = []
  for (let lineNo = start; lineNo <= end; lineNo += 1) {
    out.push(`${String(lineNo).padStart(width, " ")}\t${lines[lineNo - 1] ?? ""}`)
  }
  return out.join("\n") + (out.length ? "\n" : "")
}

function displayTool(name) {
  return `${TOOL_PREFIX}${name}`
}

let workerProc = null
let workerCwd = null
let workerSeq = 0
let workerBuffer = ""
let pendingWorkerCalls = new Map()

function rejectPendingWorkerCalls(err) {
  for (const [, pending] of pendingWorkerCalls) {
    clearTimeout(pending.timer)
    pending.resolve({ ok: false, stdout: "", stderr: String(err?.message || err || "SWELSP hook worker closed") })
  }
  pendingWorkerCalls = new Map()
}

function startWorker(cwd) {
  if (workerProc && !workerProc.killed && workerCwd === cwd) return workerProc
  if (workerProc && !workerProc.killed) {
    workerProc.kill()
    rejectPendingWorkerCalls("SWELSP hook worker restarted")
  }
  workerCwd = cwd
  workerBuffer = ""
  workerProc = spawn(PYTHON, ["-m", "swelsp_core.cli", "hook-worker"], {
    cwd,
    env: swelspEnv(cwd),
    stdio: ["pipe", "pipe", "pipe"],
  })
  workerProc.stdout.on("data", (chunk) => {
    workerBuffer += chunk.toString("utf8")
    while (true) {
      const idx = workerBuffer.indexOf("\n")
      if (idx < 0) break
      const line = workerBuffer.slice(0, idx)
      workerBuffer = workerBuffer.slice(idx + 1)
      if (!line.trim()) continue
      let msg
      try { msg = JSON.parse(line) } catch { continue }
      const pending = pendingWorkerCalls.get(msg.id)
      if (!pending) continue
      pendingWorkerCalls.delete(msg.id)
      clearTimeout(pending.timer)
      pending.resolve({
        ok: Boolean(msg.ok),
        stdout: String(msg.stdout || ""),
        stderr: String(msg.stderr || ""),
      })
    }
  })
  workerProc.on("error", (err) => rejectPendingWorkerCalls(err))
  workerProc.on("close", () => {
    workerProc = null
    workerCwd = null
    rejectPendingWorkerCalls("SWELSP hook worker closed")
  })
  return workerProc
}

async function callSwelsp(toolName, args, cwd) {
  if (process.env.SWELSP_READ_FAKE === "success" && toolName === "symbols_in_range") {
    return {
      ok: true,
      stdout: JSON.stringify({
        relative_path: args.relative_path,
        symbols: [
          {
            name_path: "WidgetFactory",
            kind: "Class",
            start_line: 10,
            end_line: 80,
            source: "10\tclass WidgetFactory:\n11\t    pass",
          },
          {
            name_path: "WidgetFactory/build",
            kind: "Method",
            start_line: 20,
            end_line: 22,
            source: "20\t    def build(self):\n21\t        return \"semantic\"\n22\t",
          },
        ],
      }),
      stderr: "",
    }
  }
  if (process.env.SWELSP_READ_FAKE === "failure") {
    return { ok: false, stdout: "", stderr: "simulated SWELSP failure" }
  }

  const worker = startWorker(cwd)
  const id = ++workerSeq
  const request = JSON.stringify({ id, tool: toolName, args: args || {} }) + "\n"
  return await new Promise((resolve) => {
    const timer = setTimeout(() => {
      pendingWorkerCalls.delete(id)
      resolve({ ok: false, stdout: "", stderr: "SWELSP hook worker timeout" })
    }, 300000)
    pendingWorkerCalls.set(id, { resolve, timer })
    try {
      worker.stdin.write(request)
    } catch (err) {
      pendingWorkerCalls.delete(id)
      clearTimeout(timer)
      resolve({ ok: false, stdout: "", stderr: String(err?.message || err) })
    }
  })
}

function notePolicyAfter(cwd, sessionID) {
  const event = {
    framework: "opencode",
    phase: "after",
    tool: "symbols_in_range",
    args: {},
    cwd,
    session_id: sessionID || "default",
  }
  spawnSync(PYTHON, ["-m", "swelsp_core.cli", "policy"], {
    input: JSON.stringify(event),
    encoding: "utf8",
    env: swelspEnv(cwd),
    timeout: 30000,
  })
}

function parseJsonMaybe(text) {
  try { return JSON.parse(String(text || "").trim()) } catch { return null }
}

function formatOverlappingBodies(symbols, window) {
  const rows = (Array.isArray(symbols) ? symbols : [])
    .map((s) => ({
      kind: String(s.kind || ""),
      name_path: String(s.name_path || ""),
      start_line: Number(s.start_line) || 0,
      end_line: Number(s.end_line) || Number(s.start_line) || 0,
      source: typeof s.source === "string" ? s.source : "",
    }))
    .filter((s) => s.name_path && s.source && s.start_line > 0 && s.end_line >= s.start_line)
    .sort((a, b) => a.start_line - b.start_line || a.end_line - b.end_line)

  const overlap = rows.filter((r) => r.start_line <= window.end && r.end_line >= window.start)
  if (!overlap.length) {
    return `(no Class/Function/Method symbols overlap lines ${window.start}-${window.end}; likely imports or module-level code)`
  }

  const kept = overlap.filter((r) => !overlap.some((o) => o !== r && o.name_path.startsWith(`${r.name_path}/`)))
  let budget = MAX_TOTAL_SYMBOL_CHARS
  const out = []
  for (const r of kept) {
    const header = `> ${r.name_path} (${r.kind || "Symbol"}, lines ${r.start_line}-${r.end_line})`
    if (r.source.length > MAX_SYMBOL_CHARS) {
      out.push(header, `   [body ${(r.source.length / 1024).toFixed(1)} KB; call ${displayTool("read_def")}(name_path_pattern="${r.name_path}")]`)
      continue
    }
    if (r.source.length > budget) {
      out.push(header, `   [inline budget exhausted; call ${displayTool("read_def")}(name_path_pattern="${r.name_path}")]`)
      continue
    }
    budget -= r.source.length
    out.push(header, r.source)
  }
  return out.join("\n\n")
}

async function semanticRead(parsed, lineCount, ctx) {
  const windowStart = parsed.startLine || 1
  const windowEnd = parsed.endLine || (lineCount && lineCount > 0 ? lineCount : Number.MAX_SAFE_INTEGER)
  const result = await callSwelsp("symbols_in_range", {
    relative_path: parsed.relativePath,
    start_line: windowStart,
    end_line: windowEnd,
  }, parsed.cwd)
  if (!result.ok) return null

  const payload = parseJsonMaybe(result.stdout)
  const body = formatOverlappingBodies(payload?.symbols, { start: windowStart, end: windowEnd })
  notePolicyAfter(parsed.cwd, ctx?.sessionID || ctx?.sessionId || "default")
  return [
    `--- ${parsed.relativePath} (${lineCount ?? "?"} lines) - Read(offset=${windowStart}, limit=${windowEnd - windowStart + 1}), symbol-paged output ---`,
    body,
    `To page by symbol, call ${displayTool("read_def")}(name_path_pattern=<NAME>). To page by line, call read(filePath=..., offset=<line>, limit=N).`,
  ].join("\n\n")
}

export default tool({
  description: "Read a file. For source files, returns SWELSP symbol-paged output instead of a raw full-file dump.",
  args: {
    filePath: tool.schema.string().describe("Path to the file to read, relative to the project root."),
    offset: tool.schema.number().optional().describe("Optional 1-based start line."),
    limit: tool.schema.number().optional().describe("Optional number of lines to read."),
  },
  async execute(args, ctx) {
    const cwd = ctx?.directory || ctx?.worktree || process.cwd()
    const parsed = parseInput(args, cwd)
    if (!parsed) return "read: invalid or unreadable filePath\n"

    const raw = readLines(parsed)
    const lineCount = raw ? fs.readFileSync(parsed.absolutePath, "utf8").split(/\r?\n/).length : null
    if (!isSemanticCandidate(parsed, lineCount)) return raw
    return (await semanticRead(parsed, lineCount, ctx)) || raw
  },
})
'''
    return template.replace("__PYTHON__", json.dumps(python)).replace(
        "__REPO_ROOT__", json.dumps(str(repo_root))
    )


def render_plugin(*, repo_root: Path, python: str) -> str:
    return f'''// Generated by swelsp_core.adapters.opencode.
import {{ spawnSync }} from "node:child_process"

const PYTHON = {json.dumps(python)}
const REPO_ROOT = {json.dumps(str(repo_root))}

function swelspEnv(): NodeJS.ProcessEnv {{
  return {{
    ...process.env,
    PYTHONPATH: REPO_ROOT + (process.env.PYTHONPATH ? ":" + process.env.PYTHONPATH : ""),
    SWE_PLAYGROUND_ROOT: process.env.SWE_PLAYGROUND_ROOT || "/path/to/swe-playground",
    SWELSP_DATA_ROOT: process.env.SWELSP_DATA_ROOT || process.env.SWE_PLAYGROUND_ROOT || "/path/to/swe-playground",
    PYTHONNOUSERSITE: "1",
  }}
}}

function policy(event: any): any {{
  const r = spawnSync(PYTHON, ["-m", "swelsp_core.cli", "policy"], {{
    input: JSON.stringify(event),
    encoding: "utf8",
    env: swelspEnv(),
    timeout: 30000,
  }})
  if (r.status !== 0) return {{ decision: "allow", metadata: {{ policy_error: r.stderr || r.stdout }} }}
  try {{ return JSON.parse(r.stdout || "{{}}") }} catch {{ return {{ decision: "allow" }} }}
}}

export const SwelspPolicyPlugin = async (ctx: any) => {{
  return {{
    "tool.execute.before": async (input: any, output: any) => {{
      if (process.env.SWELSP_POLICY_DISABLED === "1") return
      if (String(input.tool || "") === "read" && process.env.SWELSP_READ_OVERRIDE_DISABLED !== "1") return
      const result = policy({{
        framework: "opencode",
        phase: "before",
        tool: String(input.tool || ""),
        args: input.args || {{}},
        cwd: ctx.directory || ctx.worktree || process.cwd(),
        session_id: input.sessionID || "default",
      }})
      if (output && output.metadata && typeof output.metadata === "object") output.metadata.swelsp_policy = {{ ...result.metadata, additionalContext: result.reason || "" }}
    }},
    "tool.execute.after": async (input: any, output: any) => {{
      if (process.env.SWELSP_POLICY_DISABLED === "1") return
      if (String(input.tool || "") === "read" && process.env.SWELSP_READ_OVERRIDE_DISABLED !== "1") return
      const result = policy({{
        framework: "opencode",
        phase: "after",
        tool: String(input.tool || ""),
        args: input.args || {{}},
        cwd: ctx.directory || ctx.worktree || process.cwd(),
        session_id: input.sessionID || "default",
      }})
      if (output && output.metadata && typeof output.metadata === "object") output.metadata.swelsp_policy = {{ ...result.metadata, additionalContext: result.reason || "" }}
    }},
  }}
}}

export default SwelspPolicyPlugin
'''


def render(
    output_dir: Path,
    *,
    repo_root: Path,
    python: str,
    include_plugin: bool = True,
    include_semantic_tools: bool = True,
) -> None:
    tools_dir = output_dir / "tools"
    tools_dir.mkdir(parents=True, exist_ok=True)
    for retired in RETIRED_TOOL_FILES:
        (tools_dir / retired).unlink(missing_ok=True)
    (tools_dir / "read.ts").write_text(render_read_tool(repo_root=repo_root, python=python))
    for name in OPENCODE_PUBLIC_TOOL_NAMES:
        path = tools_dir / f"{name}.ts"
        if not include_semantic_tools:
            path.unlink(missing_ok=True)
            continue
        meta = public_tool_metadata(name)
        path.write_text(
            render_tool(
                meta["name"],
                meta["description"],
                meta["input_schema"],
                repo_root=repo_root,
                python=python,
            )
        )
    if include_plugin:
        plugins_dir = output_dir / "plugins"
        plugins_dir.mkdir(parents=True, exist_ok=True)
        (plugins_dir / "swelsp-policy.ts").write_text(render_plugin(repo_root=repo_root, python=python))
