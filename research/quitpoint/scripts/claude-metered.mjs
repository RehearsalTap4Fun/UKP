#!/usr/bin/env node
// 包一层 claude：原样转发输入输出，把每次调用的花费和用时记进 runs/ledger.jsonl。
// runs/budget.json：{ "since": 时间, "usd": 上限 }。从 since 起累计到上限就不再调用
import { spawn } from 'node:child_process'
import { appendFileSync, existsSync, readFileSync } from 'node:fs'
import { homedir } from 'node:os'

const ledger = new URL('../runs/ledger.jsonl', import.meta.url).pathname
const budget = new URL('../runs/budget.json', import.meta.url).pathname

if (existsSync(budget) && existsSync(ledger)) {
  const { since, usd } = JSON.parse(readFileSync(budget, 'utf8'))
  const rows = readFileSync(ledger, 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l))
  const spent = rows.filter((r) => r.at >= since).reduce((n, r) => n + (r.usd ?? 0), 0)
  if (spent >= usd) {
    console.error('quitpoint: usage limit reached, spent ' + spent.toFixed(2) + ' of ' + usd)
    process.exit(1)
  }
}

const p = spawn(homedir() + '/.local/bin/claude', process.argv.slice(2), { stdio: ['inherit', 'pipe', 'inherit'] })
let out = ''
p.stdout.on('data', (d) => {
  out += d
  process.stdout.write(d)
})
p.on('close', (code) => {
  try {
    const r = JSON.parse(out.trim().split('\n').reverse().find((l) => l.includes('"type":"result"')))
    appendFileSync(ledger, JSON.stringify({ at: new Date().toISOString(), usd: r.total_cost_usd, ms: r.duration_ms, models: Object.keys(r.modelUsage ?? {}) }) + '\n')
  } catch {}
  process.exitCode = code ?? 1
})
